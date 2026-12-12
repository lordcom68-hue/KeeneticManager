from __future__ import annotations

import errno
import io
import ntpath
import os
import stat
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402
from shiboken6 import isValid  # noqa: E402

from core.services.smb_file_service import SmbJobControl, SmbRemotePublishError, SmbShare  # noqa: E402
from ui.dialogs import smb_file_manager as gui  # noqa: E402

HOST = "192.168.50.10"
ROOT = rf"\\{HOST}\USB"
FOLDER = ROOT + r"\Folder"
REMOTE = ROOT + r"\same.txt"


class FakeShare:
    def __init__(self) -> None:
        self.dirs = {ROOT, FOLDER}
        self.files = {REMOTE: b"remote original", FOLDER + r"\same.txt": b"alternate"}
        self.attributes = {}
        self.scandir_failure = None
        self.fail_read = None
        self.fail_read_close = False
        self.fail_write = False
        self.fail_flush = False
        self.fail_write_close = False
        self.fail_replace = False
        self.lose_replace_reply = False
        self.fail_remove_stage = False
        self.pause_read = None
        self.pause_write = None
        self.pause_replace = None
        self.stat_error = None
        self.new_after_copy = None
        self.calls = []
        self.call_threads = set()
        self.connection_options = []

    def log(self, method, path, *extra, **kwargs):
        self.calls.append((method, path, *extra))
        self.call_threads.add(get_ident())
        if kwargs:
            self.connection_options.append(kwargs)

    def scandir(self, path, **kwargs):
        self.log("scandir", path, **kwargs)
        if path not in self.dirs:
            raise FileNotFoundError(path)
        for child in sorted(self.dirs | self.files.keys()):
            if child != path and ntpath.dirname(child).rstrip("\\") == path:
                yield SimpleNamespace(
                    name=ntpath.basename(child),
                    smb_info=SimpleNamespace(
                        file_attributes=self.attributes.get(child, 0x10 if child in self.dirs else 0),
                        last_write_time=None,
                        end_of_file=len(self.files.get(child, b"")),
                    ),
                )
        if self.scandir_failure == path:
            raise PermissionError("подпапка недоступна после частичного списка")

    def stat(self, path, follow_symlinks, **kwargs):
        self.log("stat", path, follow_symlinks, **kwargs)
        if self.stat_error:
            raise self.stat_error
        if path in self.dirs:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x10)
        if path in self.files:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=self.attributes.get(path, 0))
        raise FileNotFoundError(path)

    @contextmanager
    def open_file(self, path, mode, **kwargs):
        self.log("open", path, mode, **kwargs)
        if mode == "rb":
            share = self

            class Reader(io.BytesIO):
                read_count = 0

                def read(self, size=-1):
                    self.read_count += 1
                    if self.read_count == 2:
                        if share.pause_read is not None:
                            entered, release = share.pause_read
                            entered.set()
                            if not release.wait(4):
                                raise TimeoutError("test read gate")
                        if share.fail_read == path:
                            raise ConnectionResetError("read interrupted")
                    return super().read(min(size, 3))

            with Reader(self.files[path]) as source:
                yield source
                if self.fail_read_close:
                    raise ConnectionResetError("close interrupted")
            return
        if mode != "xb":
            raise AssertionError(f"Unexpected write mode '{mode}'")
        if path in self.files or path in self.dirs:
            raise FileExistsError(path)
        share = self

        class Writer(io.BytesIO):
            def write(self, data):
                if self.tell() and share.pause_write is not None:
                    entered, release = share.pause_write
                    entered.set()
                    if not release.wait(4):
                        raise TimeoutError("test write gate")
                if share.fail_write:
                    super().write(data[:2])
                    raise ConnectionResetError("write interrupted")
                # Exercise the handling of short writes, also seen on raw SMB streams.
                return super().write(data[:3])

            def flush(self):
                if share.fail_flush:
                    raise ConnectionResetError("flush interrupted")
                super().flush()

        self.files[path] = b""
        with Writer() as handle:
            try:
                yield handle
                if self.fail_write_close:
                    raise ConnectionResetError("close interrupted")
            finally:
                self.files[path] = handle.getvalue()
                self.log("close", path)
                if self.new_after_copy is not None:
                    arrived, self.new_after_copy = self.new_after_copy, None
                    self.files[arrived] = b"created by a different client"

    def replace(self, source, target, **kwargs):
        self.log("replace", source, target, **kwargs)
        if self.fail_replace:
            raise OSError(errno.ENOTSUP, "replace not supported")
        if self.pause_replace is not None:
            entered, release = self.pause_replace
            entered.set()
            if not release.wait(4):
                raise TimeoutError("test rename gate")
        self.files[target] = self.files.pop(source)
        if self.lose_replace_reply:
            raise ConnectionResetError("reply lost after publication")

    def rename(self, source, target, **kwargs):
        self.log("rename", source, target, **kwargs)
        if target in self.files or target in self.dirs:
            raise FileExistsError(target)
        self.files[target] = self.files.pop(source)

    def remove(self, path, **kwargs):
        self.log("remove", path, **kwargs)
        if self.fail_remove_stage and path.endswith(".part"):
            raise PermissionError("cannot clean up")
        if path not in self.files:
            raise FileNotFoundError(path)
        del self.files[path]

    def mkdir(self, path, **kwargs):
        self.log("mkdir", path, **kwargs)
        if path in self.dirs:
            raise FileExistsError(path)
        self.dirs.add(path)

    def rmdir(self, path, **kwargs):
        self.log("rmdir", path, **kwargs)
        if any(ntpath.dirname(item).rstrip("\\") == path for item in self.dirs | self.files.keys()):
            raise OSError(errno.ENOTEMPTY, "not empty")
        self.dirs.remove(path)


class SmbTransferTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeShare()
        self.share = SmbShare(self.fake, HOST, "USB", "user", "pass")
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.folder = Path(self.work.name)
        self.target = self.folder / "same.txt"
        self.control = SmbJobControl()

    def test_failed_read_close_never_replaces_existing_download(self) -> None:
        self.target.write_bytes(b"local original")
        self.fake.fail_read_close = True
        with self.share.session() as session, self.assertRaises(ConnectionResetError):
            session.download_file(("same.txt",), self.target, replace=True, control=self.control)
        self.assertEqual(self.target.read_bytes(), b"local original")
        self.assertEqual(list(self.folder.iterdir()), [self.target])

    def test_failed_local_publication_leaves_old_file_and_cleans_temp(self) -> None:
        self.target.write_bytes(b"local original")
        with patch("core.services.smb_file_service.os.replace", side_effect=PermissionError):
            with self.share.session() as session, self.assertRaises(PermissionError):
                session.download_file(("same.txt",), self.target, replace=True, control=self.control)
        self.assertEqual(self.target.read_bytes(), b"local original")
        self.assertEqual(list(self.folder.iterdir()), [self.target])

    def test_unapproved_local_replacement_does_not_overwrite_new_local_file(self) -> None:
        self.target.write_bytes(b"created after prompt")
        with self.share.session() as session, self.assertRaises(FileExistsError):
            session.download_file(("same.txt",), self.target, replace=False, control=self.control)
        self.assertEqual(self.target.read_bytes(), b"created after prompt")
        self.assertEqual(list(self.folder.iterdir()), [self.target])

    def test_upload_stages_and_never_replaces_if_flush_or_close_failed(self) -> None:
        self.target.write_bytes(b"local updated")
        for failure in ("fail_flush", "fail_write_close"):
            with self.subTest(failure=failure):
                setattr(self.fake, failure, True)
                with self.share.session() as session, self.assertRaises(ConnectionResetError):
                    session.upload_file(self.target, ("same.txt",), replace=True, control=self.control)
                self.assertEqual(self.fake.files[REMOTE], b"remote original")
                self.assertFalse(any(key.endswith(".part") for key in self.fake.files))
                self.assertFalse(any(call[0] == "replace" for call in self.fake.calls))
                setattr(self.fake, failure, False)

    def test_server_unsupported_replacement_does_not_fall_back_to_delete_or_truncate(self) -> None:
        self.target.write_bytes(b"local updated")
        self.fake.fail_replace = True
        with self.share.session() as session, self.assertRaisesRegex(SmbRemotePublishError, "не подтвердил"):
            session.upload_file(self.target, ("same.txt",), replace=True, control=self.control)
        self.assertEqual(self.fake.files[REMOTE], b"remote original")
        self.assertFalse(any(key.endswith(".part") for key in self.fake.files))
        self.assertFalse(any(call[0] == "rename" for call in self.fake.calls))
        self.assertNotIn(("remove", REMOTE), self.fake.calls)
        self.assertNotIn(("open", REMOTE, "wb"), self.fake.calls)

    def test_new_remote_file_during_upload_is_not_replaced_without_approval(self) -> None:
        self.target.write_bytes(b"local updated")
        target = ROOT + r"\new.txt"
        self.fake.new_after_copy = target
        with self.share.session() as session, self.assertRaises(SmbRemotePublishError):
            session.upload_file(self.target, ("new.txt",), replace=False, control=self.control)
        self.assertEqual(self.fake.files[target], b"created by a different client")
        self.assertFalse(any(key.endswith(".part") for key in self.fake.files))

    def test_lost_rename_reply_has_unknown_outcome_and_is_never_replayed(self) -> None:
        self.target.write_bytes(b"local updated")
        self.fake.lose_replace_reply = True
        with self.share.session() as session, self.assertRaisesRegex(SmbRemotePublishError, "перед повтором"):
            session.upload_file(self.target, ("same.txt",), replace=True, control=self.control)
        self.assertEqual(self.fake.files[REMOTE], b"local updated")
        self.assertEqual(sum(call[0] == "replace" for call in self.fake.calls), 1)
        self.assertNotIn(("remove", REMOTE), self.fake.calls)

    def test_stage_left_after_disconnected_cleanup_is_reported(self) -> None:
        self.target.write_bytes(b"local updated")
        self.fake.fail_write = self.fake.fail_remove_stage = True
        with self.share.session() as session, self.assertRaisesRegex(OSError, r"(?s)временный файл:.*\.part"):
            session.upload_file(self.target, ("same.txt",), replace=True, control=self.control)
        self.assertEqual(self.fake.files[REMOTE], b"remote original")

    def test_directory_download_uses_staging_and_refuses_to_merge(self) -> None:
        local_tree = self.folder / "Folder"
        self.fake.fail_read = FOLDER + r"\same.txt"
        with self.share.session() as session, self.assertRaises(ConnectionResetError):
            session.download_directory(("Folder",), local_tree, self.control)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.fake.fail_read = None
        with self.share.session() as session:
            session.download_directory(("Folder",), local_tree, self.control)
        self.assertEqual((local_tree / "same.txt").read_bytes(), b"alternate")
        self.fake.files[FOLDER + r"\same.txt"] = b"another version"
        with self.share.session() as session, self.assertRaises(FileExistsError):
            session.download_directory(("Folder",), local_tree, self.control)
        self.assertEqual((local_tree / "same.txt").read_bytes(), b"alternate")

    def test_safe_paths_and_connection_cache_reject_external_target(self) -> None:
        paths = (("..", "file"), ("a\\b",), ("a:b",), ("NUL.txt",), ("foo.txt ",))
        for parts in paths:
            with self.subTest(parts=parts), self.assertRaises(ValueError):
                self.share.path(parts)
        with self.assertRaises(ValueError):
            SmbShare(self.fake, "8.8.8.8", "USB", "user", "pass")
        with self.share.session() as session:
            session.list_entries((), self.control)
        cache = self.fake.connection_options[0]["connection_cache"]
        self.assertIsNone(cache.get(HOST + ":445"))
        with self.assertRaises(OSError):
            cache.get("other-pc:445")


class SmbDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.fake = FakeShare()
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.folder = Path(self.work.name)
        self.settings = QSettings(str(self.folder / "isolated.ini"), QSettings.Format.IniFormat)
        self.patch_gui("QSettings", return_value=self.settings)
        self.patch_gui("smbclient", self.fake)
        self.patch_gui("keyring", None)
        self.errors = self.patch_gui("QMessageBox.critical")
        self.confirm = self.patch_gui("ask_yes_no", return_value=QMessageBox.StandardButton.Yes)
        self.dialog = self.new_dialog()

    def patch_gui(self, name, *args, **kwargs):
        mock = patch.object(gui, name, *args, **kwargs) if "." not in name else patch(
            f"{gui.__name__}.{name}", *args, **kwargs,
        )
        result = mock.start()
        self.addCleanup(mock.stop)
        return result

    def new_dialog(self):
        dialog = gui.SmbFileManagerDialog(router_id=42, host=f"http://{HOST}:80", device={"share": "USB"})
        dialog.show()

        def close() -> None:
            if isValid(dialog):
                dialog.close()
                self.app.processEvents()

        self.addCleanup(close)
        return dialog

    def wait_until(self, predicate) -> None:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        self.fail("Qt SMB job did not reach the expected state")

    def idle(self) -> None:
        self.wait_until(lambda: self.dialog._job is None)

    def connect_share(self) -> None:
        self.dialog.connect_button.click()
        self.idle()
        self.assertEqual(self.dialog.path_label.text(), ROOT)
        self.assertTrue(self.dialog.connected)
        self.assertNotIn(get_ident(), self.fake.call_threads)

    def test_failed_navigation_keeps_old_path_rows_selection_and_delete_target(self) -> None:
        self.connect_share()
        self.dialog.table.selectRow(1)
        self.fake.scandir_failure = FOLDER
        self.dialog.table.cellDoubleClicked.emit(0, 0)
        self.assertEqual(self.dialog.path_label.text(), ROOT)
        self.assertFalse(self.dialog.delete_button.isEnabled())
        self.idle()
        self.assertTrue(self.errors.called)
        self.assertEqual(self.dialog.current_parts, ())
        self.assertEqual(self.dialog.path_label.text(), ROOT)
        self.assertEqual(self.dialog.table.item(1, 0).text(), "same.txt")
        self.assertEqual(self.dialog.table.selectionModel().selectedRows()[0].row(), 1)
        self.assertEqual(self.settings.value("router/42/smb/last_path"), "")
        self.dialog.delete_button.click()
        self.idle()
        self.assertIn(REMOTE, self.confirm.call_args.args[2])
        self.assertNotIn(FOLDER + r"\same.txt", self.confirm.call_args.args[2])
        self.assertNotIn(REMOTE, self.fake.files)
        self.assertIn(FOLDER + r"\same.txt", self.fake.files)

    def test_failed_go_up_and_reconnect_keep_last_successful_snapshot(self) -> None:
        self.connect_share()
        self.dialog.table.cellDoubleClicked.emit(0, 0)
        self.idle()
        self.assertEqual(self.dialog.current_parts, ("Folder",))
        self.assertEqual(self.settings.value("router/42/smb/last_path"), "Folder")
        self.fake.scandir_failure = ROOT
        self.dialog.up_button.click()
        self.idle()
        self.assertEqual(self.dialog.path_label.text(), FOLDER)
        self.assertEqual(self.dialog.table.item(0, 0).text(), "same.txt")
        self.dialog.share_edit.setText("Missing")
        self.dialog.connect_button.click()
        self.idle()
        self.assertEqual(self.dialog.path_label.text(), FOLDER)
        self.assertEqual(self.settings.value("router/42/smb/share"), "USB")
        self.assertEqual(self.settings.value("router/42/smb/last_path"), "Folder")

    def test_a_changed_address_is_not_overridden_with_saved_host(self) -> None:
        self.settings.setValue("router/42/smb/host", "192.168.50.11")
        self.settings.setValue("router/42/smb/share", "USB")
        self.settings.setValue("router/42/smb/username", "old-user")
        self.settings.setValue("router/42/smb/last_path", "Folder")
        self.dialog = self.new_dialog()
        self.assertEqual(self.dialog.host_edit.text(), HOST)
        self.assertEqual(self.dialog.username_edit.text(), "")
        self.connect_share()

    def test_unsafe_rows_are_visible_but_cannot_be_opened_or_deleted(self) -> None:
        self.fake.dirs.add(ROOT + r"\Junction")
        self.fake.attributes[ROOT + r"\Junction"] = 0x410
        self.connect_share()
        self.assertEqual(self.dialog.table.item(1, 0).text(), "Junction")
        self.assertEqual(self.dialog.table.item(1, 1).text(), "Недоступно")
        self.dialog.table.selectRow(1)
        self.assertFalse(self.dialog.delete_button.isEnabled())
        self.dialog.table.cellDoubleClicked.emit(1, 0)
        self.assertIsNone(self.dialog._job)
        self.assertEqual(self.dialog.path_label.text(), ROOT)

    def test_actual_download_button_preserves_existing_file_after_midstream_failure(self) -> None:
        self.connect_share()
        target = self.folder / "same.txt"
        target.write_bytes(b"local original")
        self.fake.fail_read = REMOTE
        self.patch_gui("QFileDialog.getExistingDirectory", return_value=str(self.folder))
        self.dialog.table.selectRow(1)
        self.dialog.download_button.click()
        self.idle()
        self.assertTrue(self.errors.called)
        self.assertIn(str(target), self.confirm.call_args.args[2])
        self.assertEqual(target.read_bytes(), b"local original")
        self.assertEqual(list(self.folder.glob(".keeneticmanager-*")), [])
        self.fake.fail_read = None
        self.dialog.download_button.click()
        self.idle()
        self.assertEqual(target.read_bytes(), self.fake.files[REMOTE])

    def test_actual_download_rejects_size_changes_without_replacing_local_file(self) -> None:
        self.connect_share()
        target = self.folder / "same.txt"
        target.write_bytes(b"local original")
        self.patch_gui("QFileDialog.getExistingDirectory", return_value=str(self.folder))
        self.dialog.table.selectRow(1)
        # Keep the directory listing unchanged while the fake file changes.
        for contents in (b"short", b"remote original plus more"):
            with self.subTest(contents=contents):
                self.errors.reset_mock()
                self.fake.files[REMOTE] = contents
                self.dialog.download_button.click()
                self.idle()
                self.assertTrue(self.errors.called)
                self.assertIn("отличается от ожидаемого", self.errors.call_args.args[2])
                self.assertEqual(target.read_bytes(), b"local original")
                self.assertEqual(list(self.folder.glob(".keeneticmanager-*")), [])

    def test_actual_download_progress_is_responsive_and_cancel_keeps_original(self) -> None:
        self.connect_share()
        target = self.folder / "same.txt"
        target.write_bytes(b"local original")
        entered, release = Event(), Event()
        self.fake.pause_read = entered, release
        self.addCleanup(release.set)
        self.patch_gui("QFileDialog.getExistingDirectory", return_value=str(self.folder))
        self.dialog.table.selectRow(1)
        self.dialog.download_button.click()
        self.wait_until(
            lambda: entered.is_set() and self.dialog.progress_bar.value() > 0,
        )
        self.assertTrue(self.dialog.cancel_button.isVisible())
        self.assertFalse(self.dialog.delete_button.isEnabled())
        self.dialog.cancel_button.click()
        self.assertIn("Отмена запрошена", self.dialog.status_label.text())
        release.set()
        self.idle()
        self.assertIn("отменена", self.dialog.status_label.text())
        self.assertEqual(target.read_bytes(), b"local original")
        self.assertEqual(list(self.folder.glob(".keeneticmanager-*")), [])

    def test_dialog_can_close_while_waiting_and_worker_never_publishes(self) -> None:
        self.connect_share()
        target = self.folder / "same.txt"
        target.write_bytes(b"local original")
        entered, release = Event(), Event()
        self.fake.pause_read = entered, release
        self.addCleanup(release.set)
        self.patch_gui("QFileDialog.getExistingDirectory", return_value=str(self.folder))
        finished = []
        self.dialog.finished.connect(finished.append)
        self.dialog.table.selectRow(1)
        self.dialog.download_button.click()
        self.wait_until(entered.is_set)
        job = self.dialog._job
        self.assertTrue(self.dialog.close())
        self.assertTrue(finished)
        self.assertTrue(job.control.cancel_requested)
        release.set()
        self.wait_until(lambda: not job.results.empty())
        self.assertEqual(target.read_bytes(), b"local original")
        self.assertEqual(list(self.folder.glob(".keeneticmanager-*")), [])

    def test_actual_upload_button_uses_exclusively_created_staging_and_server_rename(self) -> None:
        self.connect_share()
        source = self.folder / "same.txt"
        source.write_bytes(b"local updated")
        self.patch_gui("QFileDialog.getOpenFileNames", return_value=([str(source)], ""))
        self.fake.fail_write = True
        self.dialog.upload_button.click()
        self.idle()
        self.assertTrue(self.errors.called)
        self.assertIn(REMOTE, self.confirm.call_args.args[2])
        self.assertEqual(self.fake.files[REMOTE], b"remote original")
        self.assertFalse(any(key.endswith(".part") for key in self.fake.files))
        self.fake.fail_write = False
        self.dialog.upload_button.click()
        self.idle()
        self.assertEqual(self.fake.files[REMOTE], b"local updated")
        self.assertFalse(any(key.endswith(".part") for key in self.fake.files))
        replace = next(call for call in self.fake.calls if call[0] == "replace")
        self.assertEqual(replace[2], REMOTE)
        self.assertLess(self.fake.calls.index(("close", replace[1])), self.fake.calls.index(replace))
        self.assertNotIn(("open", REMOTE, "wb"), self.fake.calls)
        self.assertNotIn(get_ident(), self.fake.call_threads)

    def test_upload_preflight_permission_error_is_not_mistaken_for_missing_file(self) -> None:
        self.connect_share()
        source = self.folder / "same.txt"
        source.write_bytes(b"local updated")
        self.patch_gui("QFileDialog.getOpenFileNames", return_value=([str(source)], ""))
        self.fake.stat_error = PermissionError("unknown target, no permission")
        self.dialog.upload_button.click()
        self.idle()
        self.assertTrue(self.errors.called)
        self.assertFalse(self.confirm.called)
        self.assertFalse(any(call[0] == "open" for call in self.fake.calls))

    def test_cancel_upload_before_publish_preserves_original_and_cleans_temp(self) -> None:
        self.connect_share()
        source = self.folder / "same.txt"
        source.write_bytes(b"local updated")
        self.patch_gui("QFileDialog.getOpenFileNames", return_value=([str(source)], ""))
        entered, release = Event(), Event()
        self.fake.pause_write = entered, release
        self.addCleanup(release.set)
        self.dialog.upload_button.click()
        self.wait_until(entered.is_set)
        self.assertTrue(self.dialog.cancel_button.isVisible())
        self.dialog.cancel_button.click()
        release.set()
        self.idle()
        self.assertIn("отменена", self.dialog.status_label.text())
        self.assertEqual(self.fake.files[REMOTE], b"remote original")
        self.assertFalse(any(call[0] == "replace" for call in self.fake.calls))
        self.assertFalse(any(key.endswith(".part") for key in self.fake.files))

    def test_cancel_after_confirmed_upload_started_final_rename_does_not_lie(self) -> None:
        self.connect_share()
        source = self.folder / "same.txt"
        source.write_bytes(b"local updated")
        self.patch_gui("QFileDialog.getOpenFileNames", return_value=([str(source)], ""))
        entered, release = Event(), Event()
        self.fake.pause_replace = entered, release
        self.addCleanup(release.set)
        self.dialog.upload_button.click()
        self.wait_until(entered.is_set)
        self.dialog.cancel_button.click()
        self.assertIn("Завершаю сохранение", self.dialog.status_label.text())
        release.set()
        self.idle()
        self.assertEqual(self.dialog.status_label.text(), "Загружено файлов: 1.")
        self.assertEqual(self.fake.files[REMOTE], b"local updated")
