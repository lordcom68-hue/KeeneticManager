from __future__ import annotations

import logging
import shutil
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from typing import Any
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.app_profile import (
    APP_STORAGE_NAMESPACE,
    LEGACY_SMB_CREDENTIAL_SERVICES,
    SETTINGS_APPLICATION,
    SETTINGS_ORGANIZATION,
    SMB_CREDENTIAL_SERVICE,
)
from core.services.smb_file_service import (
    Parts,
    SmbCancelled,
    SmbEntry,
    SmbJobControl,
    SmbSession,
    SmbShare,
    is_local_host,
    valid_name,
)
from ui.message_boxes import ask_yes_no

try:
    import smbclient
except ImportError:
    smbclient = None

try:
    import keyring
except ImportError:
    keyring = None


class _SmbShutdownFilter(logging.Filter):
    """Скрывает служебное сообщение о закрытии сокета роутером."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage().lower()
        return not ("wsaeshutdown" in message and "treating as eof" in message)


logging.getLogger("smbprotocol").addFilter(_SmbShutdownFilter())


@dataclass(slots=True)
class _Job:
    control: SmbJobControl
    results: SimpleQueue
    on_success: Callable[[Any], None]
    error_title: str
    cancellable: bool
    changes_files: bool


def _run_in_background(
    operation: Callable[[SmbJobControl], Any],
    control: SmbJobControl,
    results: SimpleQueue,
) -> None:
    # The worker owns no QWidget. A dialog can be closed without waiting for a
    # blocked network call; cancellation prevents a new transfer finalization.
    try:
        control.check()
        result = operation(control)
    except Exception as error:
        results.put((None, error))
    else:
        results.put((result, None))


class SmbFileManagerDialog(QDialog):
    """Локальный SMB-файловый менеджер (без системной сессии `net use`)."""

    def __init__(
        self,
        *,
        router_id: int,
        host: str,
        device: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.host = self._normalize_host(host)
        self.settings = QSettings(
            SETTINGS_ORGANIZATION, f"{SETTINGS_APPLICATION}.UsbSmbFileManager",
        )
        self.profile_key = f"router/{router_id}/smb"
        self.credential_account = f"router-{router_id}"
        self._share: SmbShare | None = None
        self.current_parts: Parts = ()
        self._entries: list[SmbEntry] = []
        self._saved_share = ""
        self._saved_parts: Parts = ()
        self._job: _Job | None = None
        self._closed = False
        self._job_timer = QTimer(self)
        self._job_timer.setInterval(40)
        self._job_timer.timeout.connect(self._poll_job)
        QApplication.instance().aboutToQuit.connect(self._stop_jobs_on_exit)

        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("USB-накопитель — локальный SMB")
        self.resize(980, 650)
        self.setMinimumSize(760, 500)
        self._create_interface()
        self._load_settings(device or {})
        self._update_action_buttons()

    @property
    def connected(self) -> bool:
        return self._share is not None

    def _create_interface(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)
        form_widget = QWidget(self)
        form = QFormLayout(form_widget)
        form.setContentsMargins(0, 0, 0, 0)

        self.host_edit = QLineEdit(self.host)
        self.host_edit.setReadOnly(True)
        self.share_edit = QLineEdit()
        self.share_edit.setPlaceholderText("Например: USB или имя накопителя")
        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText("Пусто — гостевой доступ")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Пароль")
        self.remember_password_checkbox = QCheckBox("Запомнить пароль для этого роутера")
        self.remember_password_checkbox.setToolTip(
            "Пароль будет сохранён в Windows Credential Manager."
            if keyring is not None else "Установите пакет keyring, чтобы безопасно сохранять пароль."
        )
        form.addRow("Локальный адрес:", self.host_edit)
        form.addRow("Общий ресурс:", self.share_edit)
        form.addRow("Пользователь:", self.username_edit)
        form.addRow("Пароль:", self.password_edit)
        form.addRow("", self.remember_password_checkbox)

        toolbar = QHBoxLayout()
        self.connect_button = QPushButton("Подключить")
        self.up_button = QPushButton("Вверх")
        self.refresh_button = QPushButton("Обновить")
        self.new_folder_button = QPushButton("Новая папка")
        self.upload_button = QPushButton("Загрузить")
        self.download_button = QPushButton("Скачать")
        self.rename_button = QPushButton("Переименовать")
        self.delete_button = QPushButton("Удалить")
        self.connect_button.setObjectName("primaryButton")
        self.delete_button.setObjectName("dangerButton")

        for widget, action in (
            (self.connect_button, self.connect_share), (self.up_button, self.go_up),
            (self.refresh_button, self.refresh), (self.new_folder_button, self.create_folder),
            (self.upload_button, self.upload_files), (self.download_button, self.download_selected),
            (self.rename_button, self.rename_selected), (self.delete_button, self.delete_selected),
        ):
            toolbar.addWidget(widget)
            widget.clicked.connect(action)
        toolbar.addStretch()

        self.path_label = QLabel("Не подключено")
        self.path_label.setTextFormat(Qt.TextFormat.PlainText)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(["Имя", "Тип", "Размер", "Изменён"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        for column, width in enumerate((435, 155, 130, 165)):
            self.table.setColumnWidth(column, width)
        self.table.cellDoubleClicked.connect(self.open_row)
        self.table.itemSelectionChanged.connect(self._update_action_buttons)

        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName("Ход операции SMB")
        self.cancel_button = QPushButton("Отменить")
        self.cancel_button.setToolTip(
            "Отмена после завершения текущего запроса. Уже сохранённые файлы останутся.",
        )
        self.cancel_button.clicked.connect(self._cancel_job)
        progress = QHBoxLayout()
        progress.addWidget(self.status_label, 1)
        progress.addWidget(self.progress_bar)
        progress.addWidget(self.cancel_button)

        root.addWidget(form_widget)
        root.addLayout(toolbar)
        root.addWidget(self.path_label)
        root.addWidget(self.table, 1)
        root.addLayout(progress)

    def _load_settings(self, device: dict[str, Any]) -> None:
        saved_share = self.settings.value(f"{self.profile_key}/share", "", str)
        saved_host = self.settings.value(f"{self.profile_key}/host", "", str)
        detected_share = str(device.get("share_name") or device.get("share") or "").strip()
        self.share_edit.setText(detected_share or saved_share)
        # A changed router address must not reopen a path or reuse a password
        # belonging to the previously configured host.
        if saved_host and self._normalize_host(saved_host).lower() != self.host.lower():
            return
        self.username_edit.setText(self.settings.value(f"{self.profile_key}/username", "", str))
        self._saved_share = saved_share
        saved_parts = tuple(filter(None, self.settings.value(
            f"{self.profile_key}/last_path", "", str,
        ).split("\\")))
        if all(valid_name(part) for part in saved_parts):
            self._saved_parts = saved_parts
        self._load_saved_password()

    def _load_saved_password(self) -> None:
        if keyring is None:
            return
        try:
            password = keyring.get_password(SMB_CREDENTIAL_SERVICE, self.credential_account)
            if not password:
                for service in LEGACY_SMB_CREDENTIAL_SERVICES:
                    password = keyring.get_password(service, self.credential_account)
                    if password:
                        keyring.set_password(SMB_CREDENTIAL_SERVICE, self.credential_account, password)
                        break
        except Exception:
            password = None
        if password:
            self.password_edit.setText(password)
            self.remember_password_checkbox.setChecked(True)

    def _save_profile(self, share: SmbShare) -> None:
        self.settings.setValue(f"{self.profile_key}/share", share.name)
        self.settings.setValue(f"{self.profile_key}/username", share.username)
        self.settings.setValue(f"{self.profile_key}/host", share.host)
        if keyring is None:
            return
        if self.remember_password_checkbox.isChecked() and share.password:
            try:
                keyring.set_password(SMB_CREDENTIAL_SERVICE, self.credential_account, share.password)
            except Exception:
                QMessageBox.warning(self, "Не удалось сохранить пароль", "Хранилище паролей недоступно.")
        else:
            for service in (SMB_CREDENTIAL_SERVICE, *LEGACY_SMB_CREDENTIAL_SERVICES):
                try:
                    keyring.delete_password(service, self.credential_account)
                except Exception:
                    pass

    def _ready(self) -> bool:
        return self._job is None and not self._closed

    def _start_job(
        self,
        operation: Callable[[SmbJobControl], Any],
        on_success: Callable[[Any], None],
        *,
        status: str,
        error_title: str,
        cancellable: bool = True,
        changes_files: bool = False,
    ) -> None:
        if not self._ready():
            return
        control = SmbJobControl()
        control.report(status)
        result = SimpleQueue()
        self._job = _Job(control, result, on_success, error_title, cancellable, changes_files)
        self._update_action_buttons()
        self._poll_job()
        Thread(
            target=_run_in_background, args=(operation, control, result),
            name="keenetic-smb-job", daemon=True,
        ).start()
        self._job_timer.start()

    def _poll_job(self) -> None:
        job = self._job
        if job is None:
            return
        try:
            result, error = job.results.get_nowait()
        except Empty:
            progress = job.control.progress()
            if job.control.cancel_requested:
                label = (
                    "Завершаю сохранение текущего файла. Следующие отменены."
                    if progress.publishing else "Отмена запрошена. Жду ответа текущей операции."
                )
            else:
                label = progress.text
            if progress.total is None:
                self.progress_bar.setRange(0, 0)
                if progress.done and not job.control.cancel_requested:
                    label += f" · {self._format_size(progress.done)}"
            else:
                self.progress_bar.setRange(0, 1000)
                self.progress_bar.setValue(
                    min(1000, 1000 * progress.done // progress.total)
                    if progress.total else 0
                )
            self.status_label.setText(label)
            return

        self._job_timer.stop()
        self._job = None
        if job.changes_files:
            # A partially completed batch or failed refresh must never leave
            # interactive, stale rows after a mutation.
            self._set_entries([])
        self._update_action_buttons()
        self.status_label.clear()
        if isinstance(error, SmbCancelled):
            self.status_label.setText(
                f"{error} Нажмите «Обновить»." if job.changes_files else str(error)
            )
        elif error is not None:
            if job.changes_files:
                self.status_label.setText("Чтобы проверить состояние папки, нажмите «Обновить».")
            self._show_smb_error(job.error_title, error)
        else:
            job.on_success(result)

    def _cancel_job(self) -> None:
        if self._job is not None and self._job.cancellable:
            self._job.control.cancel()
            self.cancel_button.setEnabled(False)
            self._poll_job()

    def done(self, result: int) -> None:
        if self._job is not None:
            if not self._job.cancellable:
                self.status_label.setText("Дождитесь окончания изменения на накопителе.")
                return
        self._stop_jobs_on_exit()
        super().done(result)

    def _stop_jobs_on_exit(self) -> None:
        if self._job is not None:
            self._job.control.cancel()
            self._job = None
        self._job_timer.stop()
        self._closed = True

    def _update_action_buttons(self) -> None:
        ready = self._ready()
        connected = ready and self.connected
        selected = connected and self._selected_entry() is not None
        self.connect_button.setText("Переподключить" if self.connected else "Подключить")
        for widget in (self.share_edit, self.username_edit, self.password_edit, self.connect_button):
            widget.setEnabled(ready)
        self.remember_password_checkbox.setEnabled(ready and keyring is not None)
        self.table.setEnabled(connected)
        for widget in (self.refresh_button, self.new_folder_button, self.upload_button):
            widget.setEnabled(connected)
        for widget in (self.download_button, self.rename_button, self.delete_button):
            widget.setEnabled(selected)
        self.up_button.setEnabled(connected and bool(self.current_parts))
        self.progress_bar.setVisible(self._job is not None)
        cancellable = self._job is not None and self._job.cancellable
        self.cancel_button.setVisible(cancellable)
        self.cancel_button.setEnabled(cancellable and not self._job.control.cancel_requested)

    def connect_share(self) -> None:
        if not self._ready():
            return
        if smbclient is None:
            QMessageBox.critical(
                self, "Не установлена SMB-библиотека",
                "Установите пакет smbprotocol:\n\npython -m pip install smbprotocol",
            )
            return
        if not is_local_host(self.host):
            QMessageBox.warning(
                self, "Только локальный доступ",
                "Файловый менеджер подключается только к локальному IP-адресу Keenetic.",
            )
            return
        name = self.share_edit.text().strip().strip("\\/")
        if not valid_name(name):
            QMessageBox.warning(
                self, "Некорректное имя ресурса", "Введите только имя ресурса SMB, без пути.",
            )
            return
        share = SmbShare(
            smbclient, self.host, name, self.username_edit.text().strip(), self.password_edit.text(),
        )
        parts = self._saved_parts if name.casefold() == self._saved_share.casefold() else ()

        def connect(control: SmbJobControl) -> tuple[Parts, list[SmbEntry]]:
            with share.session() as session:
                if parts:
                    try:
                        return parts, session.list_entries(parts, control)
                    except OSError:
                        control.check()
                return (), session.list_entries((), control)

        def show_listing(result: tuple[Parts, list[SmbEntry]]) -> None:
            actual_parts, entries = result
            self._apply_listing(share, actual_parts, entries)
            self._save_profile(share)
            if parts and not actual_parts:
                self.status_label.setText("Последняя папка недоступна. Открыт общий ресурс.")

        self._start_job(
            connect, show_listing, status="Подключение к общему ресурсу…",
            error_title="Не удалось подключиться",
        )

    def _apply_listing(self, share: SmbShare, parts: Parts, entries: list[SmbEntry]) -> None:
        # One successful snapshot commits the path, table and selection together.
        self._share = share
        self.current_parts = parts
        self._saved_share = share.name
        self._saved_parts = parts
        self.path_label.setText(share.path(parts))
        self._set_entries(entries)
        self.settings.setValue(f"{self.profile_key}/last_path", "\\".join(parts))
        self._update_action_buttons()

    def _set_entries(self, entries: list[SmbEntry]) -> None:
        with QSignalBlocker(self.table):
            self._entries = entries
            self.table.clearSelection()
            self.table.clearContents()
            self.table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                label = (
                    "Недоступно" if not entry.accessible else "Папка" if entry.is_dir else "Файл"
                )
                for column, text in enumerate((
                    entry.name, label, "" if entry.is_dir else self._format_size(entry.size),
                    self._format_time(entry.modified),
                )):
                    self.table.setItem(row, column, QTableWidgetItem(text))

    def _navigate(self, parts: Parts, *, completed: str = "") -> None:
        share = self._share
        if share is None or not self._ready():
            return

        def read(control: SmbJobControl) -> list[SmbEntry]:
            with share.session() as session:
                return session.list_entries(parts, control)

        def display(entries: list[SmbEntry]) -> None:
            self._apply_listing(share, parts, entries)
            self.status_label.setText(completed)

        self._start_job(
            read, display,
            status=f"Чтение папки: {share.path(parts)}", error_title="Не удалось прочитать папку",
        )

    def refresh(self) -> None:
        self._navigate(self.current_parts)

    def go_up(self) -> None:
        if self.current_parts:
            self._navigate(self.current_parts[:-1])

    def open_row(self, row: int, _column: int) -> None:
        if self._share is None or not self._ready() or not (0 <= row < len(self._entries)):
            return
        entry = self._entries[row]
        if not entry.accessible:
            return
        parts = (*self.current_parts, entry.name)
        if entry.is_dir:
            self._navigate(parts)
        else:
            self._open_remote_file(self._share, parts, entry.size)

    def _selected_entry(self) -> SmbEntry | None:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            row = rows[0].row()
            if 0 <= row < len(self._entries) and self._entries[row].accessible:
                return self._entries[row]
        return None

    def _start_mutation(
        self,
        share: SmbShare,
        mutation: Callable[[SmbSession, SmbJobControl], None],
        status: str,
        error_title: str,
    ) -> None:
        def apply(control: SmbJobControl) -> None:
            with share.session() as session:
                mutation(session, control)
        self._start_job(
            apply, lambda _: self.refresh(), status=status, error_title=error_title,
            cancellable=False, changes_files=True,
        )

    def create_folder(self) -> None:
        share, parts = self._share, self.current_parts
        if share is None or not self._ready():
            return
        name, accepted = QInputDialog.getText(
            self, "Новая папка", f"Название папки в {share.path(parts)}:",
        )
        name = name.strip()
        if not accepted or not name:
            return
        if not valid_name(name):
            QMessageBox.warning(self, "Недопустимое имя", "Введите имя папки без пути.")
            return
        self._start_mutation(
            share, lambda session, _: session.make_directory((*parts, name)),
            "Создание папки…", "Не удалось создать папку",
        )

    def rename_selected(self) -> None:
        share, parts = self._share, self.current_parts
        entry = self._selected_entry()
        if share is None or entry is None or not self._ready():
            return
        source = (*parts, entry.name)
        name, accepted = QInputDialog.getText(
            self, "Переименовать", f"Новое имя для {share.path(source)}:", text=entry.name,
        )
        name = name.strip()
        if not accepted or not name or name == entry.name:
            return
        if not valid_name(name):
            QMessageBox.warning(self, "Недопустимое имя", "Введите имя объекта без пути.")
            return
        self._start_mutation(
            share, lambda session, _: session.rename(source, (*parts, name)),
            "Переименование…", "Не удалось переименовать",
        )

    def delete_selected(self) -> None:
        share = self._share
        entry = self._selected_entry()
        if share is None or entry is None or not self._ready():
            return
        parts = (*self.current_parts, entry.name)
        question = (
            "Удалить папку и всё её содержимое без возможности восстановления?"
            if entry.is_dir else "Удалить файл без возможности восстановления?"
        )
        if ask_yes_no(
            self, "Удалить объект", f"{question}\n\n{share.path(parts)}",
        ) != QMessageBox.StandardButton.Yes:
            return
        self._start_mutation(
            share, lambda session, control: session.delete(parts, entry.is_dir, control),
            "Удаление…", "Не удалось удалить объект",
        )

    def upload_files(self) -> None:
        share, parts = self._share, self.current_parts
        if share is None or not self._ready():
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Выберите файлы для загрузки")
        if not files:
            return
        sources = tuple(Path(file) for file in files)

        def inspect(control: SmbJobControl) -> list[tuple[Path, bool]]:
            with share.session() as session:
                planned = []
                for source in sources:
                    control.check()
                    planned.append((source, session.file_present((*parts, source.name))))
                control.check()
                return planned

        def confirm(planned: list[tuple[Path, bool]]) -> None:
            approved = [
                (source, existing) for source, existing in planned
                if not existing or self._confirm_replace(share.path((*parts, source.name)))
            ]
            if not approved:
                return

            def upload(control: SmbJobControl) -> int:
                count = 0
                with share.session() as session:
                    try:
                        for source, existing in approved:
                            session.upload_file(
                                source, (*parts, source.name), replace=existing, control=control,
                            )
                            count += 1
                    except Exception as error:
                        if not count:
                            raise
                        note = f"{error}\nУже загружено файлов: {count} из {len(approved)}."
                        if isinstance(error, SmbCancelled):
                            raise SmbCancelled(note) from error
                        raise OSError(note) from error
                return count

            def finish(count: int) -> None:
                self._navigate(parts, completed=f"Загружено файлов: {count}.")

            self._start_job(
                upload, finish, status="Загрузка…", error_title="Не удалось загрузить файл",
                changes_files=True,
            )

        self._start_job(
            inspect, confirm, status="Проверяю файлы назначения…",
            error_title="Не удалось проверить файлы назначения",
        )

    def download_selected(self) -> None:
        share = self._share
        entry = self._selected_entry()
        if share is None or entry is None or not self._ready():
            return
        selected = QFileDialog.getExistingDirectory(self, "Выберите папку для сохранения")
        if not selected:
            return
        parts = (*self.current_parts, entry.name)
        target = Path(selected) / entry.name

        def inspect(control: SmbJobControl) -> bool:
            try:
                info = target.lstat()
            except FileNotFoundError:
                return False
            control.check()
            if (
                entry.is_dir or not stat.S_ISREG(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise FileExistsError(f"Выберите папку без одноимённого объекта:\n{target}")
            return True

        def confirm(existing: bool) -> None:
            if existing and not self._confirm_replace(str(target)):
                return

            def download(control: SmbJobControl) -> None:
                with share.session() as session:
                    if entry.is_dir:
                        session.download_directory(parts, target, control)
                    else:
                        session.download_file(
                            parts, target, replace=existing, control=control, size=entry.size,
                        )

            self._start_job(
                download, lambda _: self.status_label.setText(f"Сохранено: {target}"),
                status="Скачивание…", error_title="Не удалось скачать объект",
            )

        self._start_job(
            inspect, confirm, status="Проверяю папку назначения…",
            error_title="Не удалось выбрать место для сохранения",
        )

    def _open_remote_file(self, share: SmbShare, parts: Parts, size: int) -> None:
        def download(control: SmbJobControl) -> Path:
            parent = Path(tempfile.mkdtemp(prefix=f"{APP_STORAGE_NAMESPACE}-smb-"))
            path = parent / parts[-1]
            try:
                with share.session() as session:
                    session.download_file(parts, path, replace=False, control=control, size=size)
                control.check()
            except Exception:
                shutil.rmtree(parent, ignore_errors=True)
                raise
            return path

        def open_file(path: Path) -> None:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                QMessageBox.warning(self, "Не удалось открыть файл", str(path))

        self._start_job(
            download, open_file, status="Готовлю локальную копию…",
            error_title="Не удалось открыть файл",
        )

    @staticmethod
    def _normalize_host(host: str) -> str:
        text = str(host or "").strip()
        try:
            if "://" in text:
                return unquote(urlsplit(text).hostname or "")
            if text.startswith("["):
                return unquote(urlsplit("//" + text).hostname or "")
        except ValueError:
            return ""
        text = text.split("/", 1)[0]
        return text.split(":", 1)[0] if text.count(":") == 1 else text

    @staticmethod
    def _format_size(value: int) -> str:
        size = float(value)
        for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
            if size < 1024 or unit == "ТБ":
                return f"{size:.0f} {unit}" if unit == "Б" else f"{size:.1f} {unit}"
            size /= 1024
        return f"{value} Б"

    @staticmethod
    def _format_time(value: float | None) -> str:
        try:
            return "" if value is None else datetime.fromtimestamp(value).strftime("%d.%m.%Y %H:%M")
        except (OSError, OverflowError, ValueError):
            return ""

    def _confirm_replace(self, path: str) -> bool:
        return ask_yes_no(
            self, "Заменить файл",
            f"Файл с таким именем уже существует. Заменить?\n\n{path}",
        ) == QMessageBox.StandardButton.Yes

    def _show_smb_error(self, title: str, error: Exception) -> None:
        QMessageBox.critical(self, title, str(error).strip() or error.__class__.__name__)
