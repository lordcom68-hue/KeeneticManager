from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QFileDialog,
    QMessageBox,
)

from core.app_version import APP_VERSION
from core.services.diagnostics_service import DiagnosticsService
from core.services.firmware_catalog_service import FirmwareCatalogReadError, FirmwareCatalogService
from core.services.runtime_paths import (
    DIAGNOSTICS_EXPORT_DIR,
)
from ui.dialogs.firmware_catalog_dialog import FirmwareCatalogDialog
from ui.dialogs.firmware_inspection_dialog import (
    FirmwareComparisonDialog,
    FirmwareComparisonWorker,
    FirmwareInspectionDialog,
    FirmwareInspectionWorker,
    FirmwareRouterCheckDialog,
    FirmwareRouterCheckWorker,
)
from ui.message_boxes import ask_yes_no

if TYPE_CHECKING:
    from ui.main_window import MainWindow


class RouterDiagnosticsController:
    """Coordinate the diagnostic controls, firmware dialogs and diagnostic exports."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window
        self.firmware_catalog = FirmwareCatalogService()

    def update_diagnostic_controls(self) -> None:
        window = self.window
        router_id = window.get_selected_router_id()
        selected = router_id is not None
        enabled = bool(
            selected
            and window.developer_mode_by_router.get(
                router_id,
                False,
            )
        )

        window.developer_mode_checkbox.setEnabled(selected)
        window.create_diagnostic_button.setEnabled(enabled)
        window.clear_diagnostic_button.setEnabled(enabled)
        window.inspect_firmware_button.setEnabled(
            enabled and window.firmware_inspection_worker is None
        )
        if hasattr(window, "compare_firmwares_button"):
            window.compare_firmwares_button.setEnabled(
                enabled and window.firmware_inspection_worker is None
            )
        if hasattr(window, "check_router_firmware_button"):
            window.check_router_firmware_button.setEnabled(
                enabled
                and window.router_is_fully_connected(router_id)
                and window.firmware_inspection_worker is None
            )
        if hasattr(window, "firmware_catalog_button"):
            window.firmware_catalog_button.setEnabled(
                enabled and window.firmware_inspection_worker is None
            )
        window.router_self_check_controller.update_controls()

    def open_firmware_catalog(self) -> None:
        window = self.window
        dialog = FirmwareCatalogDialog(
            self.firmware_catalog,
            window,
        )
        dialog.exec()

    def inspect_firmware(self) -> None:
        window = self.window
        if window.firmware_inspection_worker is not None:
            return
        initial_directory = str(
            window.settings.value(
                "developer/last_firmware_directory",
                str(Path.home()),
            )
            or Path.home()
        )
        if not Path(initial_directory).is_dir():
            initial_directory = str(Path.home())
        filename, _selected_filter = QFileDialog.getOpenFileName(
            window,
            "Выберите файл прошивки",
            initial_directory,
            "Образы прошивки (*.bin);;Все файлы (*)",
        )
        if not filename:
            return

        selected_path = Path(filename)
        window.settings.setValue(
            "developer/last_firmware_directory",
            str(selected_path.parent),
        )
        worker = FirmwareInspectionWorker(selected_path, window)
        window.firmware_inspection_worker = worker
        worker.progress_changed.connect(window.firmware_inspection_progress)
        worker.completed.connect(window.firmware_inspection_completed)
        worker.failed.connect(window.firmware_inspection_failed)
        worker.cancelled.connect(window.firmware_inspection_cancelled)
        worker.finished.connect(window.firmware_inspection_finished)
        self.update_diagnostic_controls()
        window.diagnostic_status_label.setText(f"Анализ прошивки «{selected_path.name}»...")
        worker.start()

    def compare_firmwares(self) -> None:
        window = self.window
        if window.firmware_inspection_worker is not None:
            return
        initial_directory = str(
            window.settings.value(
                "developer/last_firmware_directory",
                str(Path.home()),
            )
            or Path.home()
        )
        if not Path(initial_directory).is_dir():
            initial_directory = str(Path.home())

        first_filename, _selected_filter = QFileDialog.getOpenFileName(
            window,
            "Выберите первую прошивку",
            initial_directory,
            "Образы прошивки (*.bin);;Все файлы (*)",
        )
        if not first_filename:
            return
        first_path = Path(first_filename)

        second_filename, _selected_filter = QFileDialog.getOpenFileName(
            window,
            "Выберите вторую прошивку",
            str(first_path.parent),
            "Образы прошивки (*.bin);;Все файлы (*)",
        )
        if not second_filename:
            return
        second_path = Path(second_filename)
        try:
            same_file = first_path.resolve() == second_path.resolve()
        except OSError:
            same_file = first_path == second_path
        if same_file:
            QMessageBox.information(
                window,
                "Сравнение прошивок",
                "Выберите два разных файла прошивки.",
            )
            return

        window.settings.setValue(
            "developer/last_firmware_directory",
            str(second_path.parent),
        )
        worker = FirmwareComparisonWorker(
            first_path,
            second_path,
            window,
        )
        window.firmware_inspection_worker = worker
        worker.progress_changed.connect(window.firmware_inspection_progress)
        worker.completed.connect(window.firmware_comparison_completed)
        worker.failed.connect(window.firmware_inspection_failed)
        worker.cancelled.connect(window.firmware_inspection_cancelled)
        worker.finished.connect(window.firmware_inspection_finished)
        self.update_diagnostic_controls()
        window.diagnostic_status_label.setText(
            f"Сравнение «{first_path.name}» и «{second_path.name}»..."
        )
        worker.start()

    def check_firmware_for_selected_router(self) -> None:
        window = self.window
        if window.firmware_inspection_worker is not None:
            return
        router_id = window.get_selected_router_id()
        if not window.router_is_fully_connected(router_id):
            QMessageBox.warning(
                window,
                "Проверка прошивки",
                "Для точного сопоставления сначала подключитесь к роутеру.",
            )
            return
        result = window.connection_results.get(router_id)
        if result is None:
            return

        router = next(
            (item for item in window.routers if int(item.get("id", -1)) == int(router_id or -1)),
            {},
        )
        profile = getattr(result, "compatibility_profile", None)
        if not isinstance(profile, dict):
            profile = {}
        capabilities = getattr(result, "router_capabilities", None)
        if not isinstance(capabilities, dict):
            capabilities = {}
        router_name = str(router.get("name") or getattr(result, "model", "") or "Выбранный роутер")
        router_model = str(getattr(result, "model", "") or profile.get("model") or "")
        current_version = str(getattr(result, "version", "") or profile.get("release") or "")
        router_wifi_mode = str(
            profile.get("wifi_management_mode") or capabilities.get("wifi_management_mode") or ""
        )

        initial_directory = str(
            window.settings.value(
                "developer/last_firmware_directory",
                str(Path.home()),
            )
            or Path.home()
        )
        if not Path(initial_directory).is_dir():
            initial_directory = str(Path.home())
        filename, _selected_filter = QFileDialog.getOpenFileName(
            window,
            f"Выберите прошивку для «{router_name}»",
            initial_directory,
            "Образы прошивки (*.bin);;Все файлы (*)",
        )
        if not filename:
            return

        selected_path = Path(filename)
        window.settings.setValue(
            "developer/last_firmware_directory",
            str(selected_path.parent),
        )
        worker = FirmwareRouterCheckWorker(
            selected_path,
            router_name=router_name,
            router_model=router_model,
            current_version=current_version,
            router_wifi_mode=router_wifi_mode,
            parent=window,
        )
        window.firmware_inspection_worker = worker
        worker.progress_changed.connect(window.firmware_inspection_progress)
        worker.completed.connect(window.firmware_router_check_completed)
        worker.failed.connect(window.firmware_inspection_failed)
        worker.cancelled.connect(window.firmware_inspection_cancelled)
        worker.finished.connect(window.firmware_inspection_finished)
        self.update_diagnostic_controls()
        window.diagnostic_status_label.setText(
            f"Проверка «{selected_path.name}» для «{router_name}»..."
        )
        worker.start()

    def firmware_inspection_progress(
        self,
        percentage: int,
        message: str,
    ) -> None:
        window = self.window
        window.diagnostic_status_label.setText(f"{message} {max(0, min(100, int(percentage)))}%")

    def firmware_inspection_completed(self, result: object) -> None:
        window = self.window
        try:
            saved = self.firmware_catalog.upsert_inspection(result)
        except FirmwareCatalogReadError as error:
            window.diagnostic_status_label.setText(error.recovery_message)
        else:
            window.diagnostic_status_label.setText(
                "Анализ завершён, запись добавлена в каталог."
                if saved is not None
                else "Анализ завершён, но каталог сохранить не удалось."
            )
        if window._shutdown_in_progress:
            return
        dialog = FirmwareInspectionDialog(result, window)
        dialog.exec()

    def firmware_comparison_completed(self, result: object) -> None:
        window = self.window
        try:
            first_saved = self.firmware_catalog.upsert_inspection(result.first)
            second_saved = self.firmware_catalog.upsert_inspection(result.second)
        except FirmwareCatalogReadError as error:
            window.diagnostic_status_label.setText(error.recovery_message)
        else:
            window.diagnostic_status_label.setText(
                "Сравнение завершено, обе записи добавлены в каталог."
                if first_saved is not None and second_saved is not None
                else "Сравнение завершено, но каталог сохранён не полностью."
            )
        if window._shutdown_in_progress:
            return
        dialog = FirmwareComparisonDialog(result, window)
        dialog.exec()

    def firmware_router_check_completed(self, result: object) -> None:
        window = self.window
        try:
            saved = self.firmware_catalog.record_router_check(result)
        except FirmwareCatalogReadError as error:
            window.diagnostic_status_label.setText(error.recovery_message)
        else:
            window.diagnostic_status_label.setText(
                "Проверка завершена, вердикт сохранён в каталоге."
                if saved is not None
                else "Проверка завершена, но каталог сохранить не удалось."
            )
        if window._shutdown_in_progress:
            return
        dialog = FirmwareRouterCheckDialog(result, window)
        dialog.exec()

    def firmware_inspection_failed(self, message: str) -> None:
        window = self.window
        text = str(message or "Не удалось проанализировать прошивку.")
        window.diagnostic_status_label.setText(text)
        if not window._shutdown_in_progress:
            QMessageBox.warning(
                window,
                "Анализ прошивки",
                text,
            )

    def firmware_inspection_cancelled(self) -> None:
        window = self.window
        window.diagnostic_status_label.setText("Анализ прошивки отменён.")

    def firmware_inspection_finished(self) -> None:
        window = self.window
        worker = window.sender()
        if worker is window.firmware_inspection_worker:
            window.firmware_inspection_worker = None
        if isinstance(
            worker,
            (
                FirmwareInspectionWorker,
                FirmwareComparisonWorker,
                FirmwareRouterCheckWorker,
            ),
        ):
            worker.deleteLater()
        if not window._shutdown_in_progress:
            self.update_diagnostic_controls()

    def diagnostic_application_settings(
        self,
    ) -> dict[str, object]:
        window = self.window
        return {
            "application_version": APP_VERSION,
            "monitor_interval_ms": window.monitor_interval_ms,
            "auto_refresh_enabled": bool(window.auto_refresh_checkbox.isChecked()),
            "reachability_checks_enabled": bool(window.reachability_checkbox.isChecked()),
            "selected_router_id": window.get_selected_router_id(),
            "developer_mode_enabled": bool(window.developer_mode_checkbox.isChecked()),
        }

    def create_diagnostic_archive(self) -> None:
        window = self.window
        router_id = window.get_selected_router_id()

        if router_id is None:
            QMessageBox.warning(
                window,
                "Роутер не выбран",
                "Выберите роутер.",
            )
            return

        initial_directory = str(
            window.settings.value(
                "developer/last_directory",
                str(DIAGNOSTICS_EXPORT_DIR),
            )
        )
        if not Path(initial_directory).is_dir():
            try:
                DIAGNOSTICS_EXPORT_DIR.mkdir(
                    parents=True,
                    exist_ok=True,
                )
                initial_directory = str(DIAGNOSTICS_EXPORT_DIR)
            except OSError:
                initial_directory = str(Path.home())

        directory = QFileDialog.getExistingDirectory(
            window,
            "Папка для диагностического архива",
            initial_directory,
        )

        if not directory:
            return

        window.settings.setValue(
            "developer/last_directory",
            directory,
        )

        window.create_diagnostic_button.setEnabled(False)
        window.clear_diagnostic_button.setEnabled(False)
        window.diagnostic_status_label.setText("Создание диагностического архива...")

        monitor = window.router_monitors.get(router_id)
        application_settings = self.diagnostic_application_settings()

        if monitor is not None and window.router_is_fully_connected(router_id):
            monitor.request_diagnostic_archive(
                directory,
                application_settings=application_settings,
            )
            return

        try:
            archive_path = DiagnosticsService(database=window.database).create_offline_archive(
                destination=directory,
                router_id=router_id,
                application_settings=application_settings,
                last_result=window.last_monitor_results.get(router_id),
            )
        except Exception as error:
            self.diagnostic_action_completed(
                router_id,
                "create",
                False,
                str(error),
            )
            return

        self.diagnostic_action_completed(
            router_id,
            "create",
            True,
            str(archive_path),
        )

    def clear_diagnostic_data(self) -> None:
        window = self.window
        router_id = window.get_selected_router_id()

        if router_id is None:
            return

        answer = ask_yes_no(
            window,
            "Очистить диагностику",
            (
                "Удалить накопленные RCI-снимки, журнал "
                "диагностических событий и локальную историю "
                "попыток подключения?"
            ),
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        window.create_diagnostic_button.setEnabled(False)
        window.clear_diagnostic_button.setEnabled(False)
        window.diagnostic_status_label.setText("Очистка диагностических данных...")

        monitor = window.router_monitors.get(router_id)
        if monitor is not None and window.router_is_fully_connected(router_id):
            monitor.request_clear_diagnostics()
        else:
            DiagnosticsService(database=window.database).clear_local_data(router_id)
            self.diagnostic_action_completed(
                router_id,
                "clear",
                True,
                "Локальная история диагностики очищена.",
            )

    def diagnostic_action_completed(
        self,
        router_id: int,
        action: str,
        success: bool,
        message: str,
    ) -> None:
        window = self.window
        if router_id != window.get_selected_router_id():
            return

        self.update_diagnostic_controls()

        if action == "create":
            if success:
                window.diagnostic_status_label.setText(f"Архив создан: {message}")
                QMessageBox.information(
                    window,
                    "Диагностический архив создан",
                    message,
                )
            else:
                window.diagnostic_status_label.setText(f"Ошибка создания архива: {message}")
                QMessageBox.warning(
                    window,
                    "Архив не создан",
                    message,
                )
            return

        if action == "clear":
            if success:
                window.diagnostic_status_label.setText("Диагностические данные очищены.")
                QMessageBox.information(
                    window,
                    "Диагностика",
                    message,
                )
            else:
                window.diagnostic_status_label.setText(f"Ошибка очистки: {message}")
                QMessageBox.warning(
                    window,
                    "Диагностика",
                    message,
                )
