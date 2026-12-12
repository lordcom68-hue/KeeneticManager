"""Blocking SMB operations for the file manager's background jobs."""

from __future__ import annotations

import errno
import ipaddress
import logging
import os
import stat
import tempfile
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock
from typing import BinaryIO
from uuid import uuid4


_LOG = logging.getLogger(__name__)
_CHUNK_SIZE = 256 * 1024
_REPARSE_POINT = 0x400
_DIRECTORY = 0x10
_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "0123456789¹²³"
}
Parts = tuple[str, ...]


def is_local_host(host: str) -> bool:
    if any(char in host for char in "\\/\r\n"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        not address.is_unspecified and not address.is_multicast
        and (address.is_private or address.is_link_local or address.is_loopback)
    )


def valid_name(name: str) -> bool:
    """Accept a single portable file name, not an alternate path or stream."""
    return (
        bool(name)
        and not name.endswith((".", " "))
        and not any(ord(char) < 32 or char in '<>:"/\\|?*' for char in name)
        and name.split(".", 1)[0].rstrip().upper() not in _DEVICE_NAMES
    )


@dataclass(frozen=True, slots=True)
class SmbEntry:
    name: str
    is_dir: bool
    size: int
    modified: float | None
    accessible: bool = True


class SmbCancelled(Exception):
    """Cancellation accepted before publication (previous batch files may be saved)."""


class SmbRemotePublishError(OSError):
    """The server did not confirm the final rename; don't replay it automatically."""


@dataclass(frozen=True, slots=True)
class SmbProgress:
    text: str = ""
    done: int = 0
    total: int | None = None
    publishing: bool = False


class SmbJobControl:
    def __init__(self) -> None:
        self._cancelled = Event()
        self._lock = Lock()
        self._progress = SmbProgress()

    def cancel(self) -> None:
        with self._lock:
            self._cancelled.set()

    @property
    def cancel_requested(self) -> bool:
        return self._cancelled.is_set()

    def check(self) -> None:
        if self.cancel_requested:
            raise SmbCancelled("Операция отменена.")

    def report(self, text: str, done: int = 0, total: int | None = None) -> None:
        with self._lock:
            self._progress = SmbProgress(text, done, total)

    def progress(self) -> SmbProgress:
        with self._lock:
            return self._progress

    @contextmanager
    def publishing(self):
        # Atomically test the cancel flag before dispatching the final rename.
        # Once entered, finish this file; cancellation can stop the next one.
        with self._lock:
            self.check()
            old = self._progress
            self._progress = SmbProgress(old.text, old.done, old.total, publishing=True)
        try:
            yield
        finally:
            with self._lock:
                self._progress = old


@dataclass(frozen=True, slots=True)
class SmbShare:
    client: object = field(repr=False)
    host: str
    name: str
    username: str = field(repr=False)
    password: str = field(repr=False)

    def __post_init__(self) -> None:
        if not is_local_host(self.host) or not valid_name(self.name):
            raise ValueError("Для SMB укажите локальный IP-адрес и имя общего ресурса.")

    def path(self, parts: Parts = ()) -> str:
        if not all(valid_name(part) for part in (self.name, *parts)):
            raise ValueError("Небезопасное имя в пути SMB.")
        return "\\\\" + "\\".join((self.host, self.name, *parts))

    @contextmanager
    def session(self):
        session = SmbSession(self)
        try:
            yield session
        finally:
            session.close()


class _LocalConnectionCache(dict):
    def __init__(self, host: str) -> None:
        super().__init__()
        self._server = f"{host.lower()}:445"

    def get(self, key, default=None):
        if key != self._server:
            raise OSError("Общий ресурс перенаправляет запрос на другой сервер SMB.")
        return super().get(key, default)


class SmbSession:
    def __init__(self, share: SmbShare) -> None:
        self.share = share
        # A job owns its sessions. Never reset global SMB connections/credentials
        # or borrow somebody else's credentials for this or another router.
        self._cache = _LocalConnectionCache(share.host)
        self._options = {
            "username": share.username or None,
            "password": share.password or None,
            "connection_timeout": 8,
            "connection_cache": self._cache,
        }

    def close(self) -> None:
        # All file/directory handles have already been closed in their respective
        # context managers. Closing our private transport avoids a second network
        # round trip (and unbounded TREE_DISCONNECT wait) during cleanup.
        for connection in self._cache.values():
            try:
                connection.disconnect(close=False)
            except Exception:
                _LOG.debug("Could not close SMB job transport", exc_info=True)
        self._cache.clear()

    def _call(self, method: str, *args, **kwargs):
        return getattr(self.share.client, method)(*args, **self._options, **kwargs)

    def list_entries(self, parts: Parts, control: SmbJobControl) -> list[SmbEntry]:
        path = self.share.path(parts)
        control.report(f"Чтение папки: {path}")
        control.check()
        entries = []
        # smbprotocol 1.14 returns a generator; newer versions return an
        # iterator with .close(). Both support deterministic cleanup this way.
        with closing(self._call("scandir", path)) as iterator:
            for item in iterator:
                control.check()
                info = item.smb_info
                directory = bool(info.file_attributes & _DIRECTORY)
                modified = None
                if info.last_write_time is not None:
                    with suppress(ValueError, OverflowError, OSError):
                        modified = info.last_write_time.timestamp()
                entries.append(SmbEntry(
                    item.name,
                    directory,
                    0 if directory else int(info.end_of_file),
                    modified,
                    valid_name(item.name) and not bool(info.file_attributes & _REPARSE_POINT),
                ))
        control.check()
        return sorted(entries, key=lambda entry: (not entry.is_dir, entry.name.casefold()))

    def file_present(self, parts: Parts) -> bool:
        path = self.share.path(parts)
        try:
            result = self._call("stat", path, follow_symlinks=False)
        except OSError as error:
            if isinstance(error, FileNotFoundError) or error.errno == errno.ENOENT:
                return False
            raise
        if stat.S_ISDIR(result.st_mode):
            raise IsADirectoryError(f"По этому пути уже существует папка: {path}")
        if not stat.S_ISREG(result.st_mode) or result.st_file_attributes & _REPARSE_POINT:
            raise OSError(f"Замена ссылки или специального объекта не разрешена: {path}")
        return True

    def make_directory(self, parts: Parts) -> None:
        self._call("mkdir", self.share.path(parts))

    def rename(self, source: Parts, target: Parts) -> None:
        self._call("rename", self.share.path(source), self.share.path(target))

    def delete(self, parts: Parts, directory: bool, control: SmbJobControl) -> None:
        if directory:
            entries = self.list_entries(parts, control)
            for entry in entries:
                self._require_accessible(entry)
            for entry in entries:
                self.delete((*parts, entry.name), entry.is_dir, control)
        control.check()
        self._call("rmdir" if directory else "remove", self.share.path(parts))

    @staticmethod
    def _require_accessible(entry: SmbEntry) -> None:
        if not entry.accessible:
            raise ValueError(f"Ссылки и непереносимые имена не поддерживаются: {entry.name!r}")

    def upload_file(
        self, source: Path, parts: Parts, *, replace: bool, control: SmbJobControl,
    ) -> None:
        """Write an exclusive sibling, then request one same-share rename."""
        target = self.share.path(parts)
        staged = self.share.path((*parts[:-1], f".keeneticmanager-{uuid4().hex}.part"))
        owns_stage = False
        try:
            control.check()
            with source.open("rb") as local:
                first = os.fstat(local.fileno())
                if not stat.S_ISREG(first.st_mode):
                    raise OSError(f"Не обычный файл: {source}")
                with self._call("open_file", staged, mode="xb", buffering=0) as remote:
                    owns_stage = True
                    copied = _copy(local, remote, control, f"Загрузка: {source.name}", first.st_size)
                    if copied != first.st_size or os.fstat(local.fileno()).st_mtime_ns != first.st_mtime_ns:
                        raise OSError(f"Файл изменился во время чтения: {source}")
                    remote.flush()
            # The SMB source handle must be closed successfully before rename.
            with control.publishing():
                try:
                    self._call("replace" if replace else "rename", staged, target)
                except Exception as error:
                    raise SmbRemotePublishError(
                        f"Сервер не подтвердил сохранение файла:\n{target}\n\n"
                        "Проверьте файл на накопителе перед повтором. Менеджер не удалял "
                        "исходный файл и не открывал его на запись. Если сервер не "
                        f"поддерживает замену, загрузите под другим именем.\n\n{error}"
                    ) from error
            owns_stage = False
        except Exception as original:
            if owns_stage:
                try:
                    self._call("remove", staged)
                except OSError as cleanup:
                    if not (isinstance(cleanup, FileNotFoundError) or cleanup.errno == errno.ENOENT):
                        raise OSError(
                            f"{original}\n\nНе удалось убрать временный файл:\n{staged}\n{cleanup}"
                        ) from original
                except Exception as cleanup:
                    raise OSError(
                        f"{original}\n\nНе удалось убрать временный файл:\n{staged}\n{cleanup}"
                    ) from original
            raise

    def download_file(
        self, parts: Parts, target: Path, *, replace: bool, control: SmbJobControl,
        size: int | None = None,
    ) -> None:
        path = self.share.path(parts)
        staged = None
        try:
            control.check()
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".keeneticmanager-", suffix=".part", dir=target.parent, delete=False,
            ) as local:
                staged = Path(local.name)
                with self._call("open_file", path, mode="rb", share_access="r") as remote:
                    copied = _copy(
                        remote, local, control, f"Скачивание: {target.name}", size,
                        exact_total=True,
                    )
                    if size is not None and copied != size:
                        raise _download_size_error()
                local.flush()
                os.fsync(local.fileno())
            with control.publishing():
                if replace:
                    os.replace(staged, target)
                elif os.name == "nt":
                    # Windows rename fails if the destination exists.
                    staged.rename(target)
                else:
                    # POSIX rename replaces a file; an exclusive link instead
                    # preserves a new file that appeared after the dialog check.
                    os.link(staged, target)
        finally:
            if staged is not None:
                with suppress(FileNotFoundError):
                    staged.unlink()

    def _fill_download_tree(self, parts: Parts, folder: Path, control: SmbJobControl) -> None:
        for item in self.list_entries(parts, control):
            control.check()
            self._require_accessible(item)
            child = folder / item.name
            child_parts = (*parts, item.name)
            if item.is_dir:
                child.mkdir()
                self._fill_download_tree(child_parts, child, control)
            else:
                self.download_file(child_parts, child, replace=False, control=control, size=item.size)

    def download_directory(self, parts: Parts, target: Path, control: SmbJobControl) -> None:
        if os.path.lexists(target):
            raise FileExistsError(f"Выберите папку без одноимённого объекта: {target}")
        # Stage the entire folder out of sight; never merge with an existing one.
        with tempfile.TemporaryDirectory(prefix=".keeneticmanager-", dir=target.parent) as workspace:
            staged = Path(workspace) / "download"
            staged.mkdir()
            self._fill_download_tree(parts, staged, control)
            with control.publishing():
                if os.name == "nt":
                    staged.rename(target)
                else:
                    target.mkdir()  # Exclusive reservation; do not replace an existing directory.
                    try:
                        staged.rename(target)
                    except OSError:
                        with suppress(OSError):
                            target.rmdir()
                        raise


def _download_size_error() -> OSError:
    return OSError("Размер скачанного файла отличается от ожидаемого. Обновите список и повторите.")


def _copy(
    source: BinaryIO, destination: BinaryIO, control: SmbJobControl, label: str, total: int | None,
    *, exact_total: bool = False,
) -> int:
    done = 0
    control.report(label, done, total)
    while True:
        control.check()
        data = source.read(_CHUNK_SIZE)
        control.check()
        if not data:
            return done
        if exact_total and total is not None and done + len(data) > total:
            raise _download_size_error()
        chunk = memoryview(data)
        while chunk:
            control.check()
            written = destination.write(chunk)
            if written is None or not 0 < written <= len(chunk):
                raise OSError("Не удалось записать блок файла полностью.")
            chunk = chunk[written:]
            done += written
        control.report(label, done, total)
