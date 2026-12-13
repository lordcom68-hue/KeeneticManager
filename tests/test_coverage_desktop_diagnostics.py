from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QFileDialog, QLabel, QMainWindow, QMessageBox, QPushButton,
)

from core.services.firmware_inspection_service import (  # noqa: E402
    FirmwareInspectionCancelled, FirmwareInspectionService,
)
from tests.test_firmware_inspection_service import build_uimage  # noqa: E402
from ui.controllers.router_diagnostics_controller import RouterDiagnosticsController  # noqa: E402
from ui.dialogs.firmware_inspection_dialog import (  # noqa: E402
    FirmwareComparisonDialog,
    FirmwareComparisonWorker,
    FirmwareInspectionDialog,
    FirmwareInspectionWorker,
    FirmwareRouterCheckDialog,
    FirmwareRouterCheckWorker,
)
from ui.main_window import MainWindow  # noqa: E402
from ui.widgets.journal_tab import JournalTab  # noqa: E402


class DesktopDiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.window = QMainWindow()
        self.addCleanup(self.window.close)
        self.window.settings = QSettings(str(self.root / "app.ini"), QSettings.Format.IniFormat)
        self.router = 3
        self.online = False
        self.window.get_selected_router_id = lambda: self.router
        self.window.router_is_fully_connected = lambda router: self.online and router == self.router
        self.window.developer_mode_by_router = {3: True}
        self.window.firmware_inspection_worker = None
        self.window._shutdown_in_progress = False
        self.window.routers = [{"id": 3, "name": "Fixture router"}]
        self.window.connection_results = {3: SimpleNamespace(
            compatibility_profile={"model": "KN-2311", "release": "5.01.C.2.0-2"},
            router_capabilities={"wifi_management_mode": "mws"},
        )}
        self.window.last_monitor_results = {3: SimpleNamespace(success=False)}
        self.monitor = Mock()
        self.window.router_monitors = {3: self.monitor}
        self.window.monitor_interval_ms = 2000
        self.window.auto_refresh_checkbox = SimpleNamespace(isChecked=lambda: True)
        self.window.reachability_checkbox = SimpleNamespace(isChecked=lambda: True)
        self.window.database = Mock()
        self.window.router_self_check_controller = Mock()
        self.window.diagnostic_status_label = QLabel(parent=self.window)
        for name in (
            "developer_mode_checkbox", "create_diagnostic_button", "clear_diagnostic_button",
            "inspect_firmware_button", "compare_firmwares_button", "check_router_firmware_button",
            "firmware_catalog_button",
        ):
            setattr(self.window, name, QPushButton(self.window))
        self.window.developer_mode_checkbox.setCheckable(True)
        self.window.developer_mode_checkbox.setChecked(True)
        for callback in (
            "firmware_inspection_progress", "firmware_inspection_completed",
            "firmware_comparison_completed", "firmware_router_check_completed",
            "firmware_inspection_failed", "firmware_inspection_cancelled",
            "firmware_inspection_finished",
        ):
            setattr(self.window, callback, Mock())
        self.controller = RouterDiagnosticsController(self.window)
        self.controller.firmware_catalog = Mock()
        self.window.settings.setValue("developer/last_directory", str(self.root))

    def test_cancelled_archive_and_clear_leave_local_data_untouched(self):
        with (
            patch.object(QFileDialog, "getExistingDirectory", return_value="") as choose,
            patch("ui.controllers.router_diagnostics_controller.DiagnosticsService") as service,
            patch("ui.controllers.router_diagnostics_controller.ask_yes_no",
                  return_value=QMessageBox.StandardButton.No) as confirm,
        ):
            self.controller.create_diagnostic_archive()
            self.controller.clear_diagnostic_data()
        choose.assert_called_once()
        self.assertIn("локальную историю", confirm.call_args.args[2])
        service.assert_not_called()
        self.assertEqual(self.monitor.mock_calls, [])
        self.assertTrue(self.window.create_diagnostic_button.isEnabled())
        self.assertTrue(self.window.clear_diagnostic_button.isEnabled())

    def test_offline_archive_passes_local_result_and_surfaces_write_failure(self):
        with (
            patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)),
            patch("ui.controllers.router_diagnostics_controller.DiagnosticsService") as factory,
            patch.object(QMessageBox, "warning") as warning,
        ):
            factory.return_value.create_offline_archive.side_effect = OSError("Fixture: disk full")
            self.controller.create_diagnostic_archive()
        factory.assert_called_once_with(database=self.window.database)
        archive = factory.return_value.create_offline_archive.call_args.kwargs
        self.assertEqual(archive["destination"], str(self.root))
        self.assertEqual(archive["router_id"], 3)
        self.assertIs(archive["last_result"], self.window.last_monitor_results[3])
        self.assertEqual(archive["application_settings"]["monitor_interval_ms"], 2000)
        self.assertTrue(archive["application_settings"]["developer_mode_enabled"])
        warning.assert_called_once_with(self.window, "Архив не создан", "Fixture: disk full")
        self.assertIn("Ошибка создания архива", self.window.diagnostic_status_label.text())
        self.assertTrue(self.window.create_diagnostic_button.isEnabled())
        self.monitor.request_diagnostic_archive.assert_not_called()

    def test_online_archive_releases_controls_only_for_selected_router(self):
        self.online = True
        with (
            patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)),
            patch("ui.controllers.router_diagnostics_controller.DiagnosticsService") as offline,
            patch.object(QMessageBox, "information") as information,
        ):
            self.controller.create_diagnostic_archive()
            offline.assert_not_called()
            self.monitor.request_diagnostic_archive.assert_called_once()
            self.assertFalse(self.window.create_diagnostic_button.isEnabled())
            self.controller.diagnostic_action_completed(8, "create", True, "Other router")
            information.assert_not_called()
            self.assertFalse(self.window.create_diagnostic_button.isEnabled())
            self.controller.diagnostic_action_completed(3, "create", True, "saved.zip")
        information.assert_called_once_with(self.window, "Диагностический архив создан", "saved.zip")
        self.assertEqual(self.window.diagnostic_status_label.text(), "Архив создан: saved.zip")
        self.assertTrue(self.window.create_diagnostic_button.isEnabled())

    def test_firmware_file_choosers_do_not_start_an_invalid_comparison(self):
        first = self.root / "first.bin"
        first.write_bytes(b"synthetic")
        with (
            patch.object(
                QFileDialog, "getOpenFileName",
                side_effect=[(str(first), ""), ("", ""), (str(first), ""), (str(first), "")],
            ) as choose,
            patch("ui.controllers.router_diagnostics_controller.FirmwareComparisonWorker") as worker,
            patch.object(QMessageBox, "information") as information,
        ):
            self.controller.compare_firmwares()
            information.assert_not_called()
            self.controller.compare_firmwares()
        self.assertEqual(choose.call_count, 4)
        worker.assert_not_called()
        self.assertEqual(information.call_args.args[-1], "Выберите два разных файла прошивки.")
        self.assertIsNone(self.window.firmware_inspection_worker)
        self.assertEqual(first.read_bytes(), b"synthetic")

    def test_firmware_check_uses_only_snapshot_and_declines_before_file_picker_when_offline(self):
        selected = self.root / "fixture.bin"
        with (
            patch.object(QFileDialog, "getOpenFileName", return_value=(str(selected), "")) as choose,
            patch.object(QMessageBox, "warning") as warning,
            patch("ui.controllers.router_diagnostics_controller.FirmwareRouterCheckWorker") as worker,
        ):
            self.controller.check_firmware_for_selected_router()
            choose.assert_not_called()
            warning.assert_called_once()
            self.online = True
            self.controller.check_firmware_for_selected_router()
            self.controller.check_firmware_for_selected_router()  # Existing worker owns the slot.
        choose.assert_called_once()
        worker.assert_called_once_with(
            selected, router_name="Fixture router", router_model="KN-2311",
            current_version="5.01.C.2.0-2", router_wifi_mode="mws", parent=self.window,
        )
        worker.return_value.start.assert_called_once()
        self.assertFalse(self.window.check_router_firmware_button.isEnabled())
        self.assertEqual(self.monitor.mock_calls, [])
        self.controller.firmware_inspection_progress(145, "Fixture progress")
        self.assertEqual(self.window.diagnostic_status_label.text(), "Fixture progress 100%")
        self.controller.firmware_inspection_cancelled()
        self.assertIn("отменён", self.window.diagnostic_status_label.text())

    def test_qa_real_firmware_workers_read_only_and_failed_input_has_no_success_event(self):
        first = self.root / "first.bin"
        second = self.root / "second.bin"
        image_a = build_uimage(ported=False)
        image_b = build_uimage(ported=False, version=b"5.01.C.3.0-1")
        first.write_bytes(image_a)
        second.write_bytes(image_b)
        inspect = FirmwareInspectionWorker(first)
        compare = FirmwareComparisonWorker(first, second)
        check = FirmwareRouterCheckWorker(
            first, router_name="Fixture", router_model="KN-2311",
            current_version="5.01.C.2.0-2", router_wifi_mode="mws",
        )
        for worker, dialog_type in (
            (inspect, FirmwareInspectionDialog),
            (compare, FirmwareComparisonDialog),
            (check, FirmwareRouterCheckDialog),
        ):
            with self.subTest(dialog=dialog_type.__name__):
                results, failures, progress = [], [], []
                worker.completed.connect(results.append)
                worker.failed.connect(failures.append)
                worker.progress_changed.connect(lambda value, _message, progress=progress: progress.append(value))
                worker.run()
                self.assertEqual(failures, [])
                self.assertEqual(len(results), 1)
                self.assertTrue(progress and min(progress) >= 0 and max(progress) <= 100)
                dialog = dialog_type(results[0])
                self.addCleanup(dialog.close)
                self.assertTrue(dialog.report_view.isReadOnly())
                self.assertIn("KN-2311", dialog.report_view.toPlainText())
                clipboard = Mock()
                with patch.object(QApplication, "clipboard", return_value=clipboard):
                    dialog.copy_report()
                clipboard.setText.assert_called_once_with(dialog.report)
                report = self.root / (dialog_type.__name__ + ".txt")
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(report), "")):
                    dialog.save_report()
                self.assertEqual(report.read_text(encoding="utf-8"), dialog.report + "\n")
        self.assertEqual(first.read_bytes(), image_a)
        self.assertEqual(second.read_bytes(), image_b)

        missing = FirmwareInspectionWorker(self.root / "missing.bin")
        complete, failed = Mock(), Mock()
        missing.completed.connect(complete)
        missing.failed.connect(failed)
        missing.run()
        complete.assert_not_called()
        failed.assert_called_once()

    def test_firmware_worker_cancellation_is_not_an_error_or_success(self):
        first, second = self.root / "first.bin", self.root / "second.bin"
        for worker in (
            FirmwareInspectionWorker(first),
            FirmwareComparisonWorker(first, second),
            FirmwareRouterCheckWorker(
                first, router_name="Fixture", router_model="KN-2311",
                current_version="", router_wifi_mode="",
            ),
        ):
            with self.subTest(worker=type(worker).__name__):
                complete, failed, cancelled = Mock(), Mock(), Mock()
                worker.completed.connect(complete)
                worker.failed.connect(failed)
                worker.cancelled.connect(cancelled)
                with patch.object(FirmwareInspectionService, "inspect",
                                  side_effect=FirmwareInspectionCancelled("fixture stopped")):
                    worker.run()
                cancelled.assert_called_once()
                complete.assert_not_called()
                failed.assert_not_called()

    def test_journal_refresh_never_applies_another_router_result(self):
        self.window.journal_tab = JournalTab(self.window)
        self.window.journal_tab.set_router(3)
        MainWindow.refresh_system_log(self.window, 150)
        self.assertIn("Сначала подключитесь", self.window.journal_tab.status_label.text())
        self.monitor.request_system_log.assert_not_called()
        self.online = True
        MainWindow.refresh_system_log(self.window, 150)
        self.monitor.request_system_log.assert_called_once_with(150)
        self.assertFalse(self.window.journal_tab.refresh_button.isEnabled())

        self.router = 8
        self.window.journal_tab.set_router(8)
        MainWindow.system_log_completed(self.window, 3, True, "old reply", [{"message": "router A only"}])
        self.assertEqual(self.window.journal_tab.visible_entries, [])
        self.assertNotIn("old reply", self.window.statusBar().currentMessage())
        MainWindow.system_log_completed(
            self.window, 8, False, "не поддерживается этой версией KeeneticOS", None,
        )
        self.assertFalse(self.window.journal_tab.limit_combo.isEnabled())
        self.assertTrue(self.window.journal_tab.refresh_button.isEnabled())

    def test_journal_export_file_failure_and_cancel_preserve_source(self):
        tab = JournalTab(self.window)
        tab.set_router(3)
        tab.set_entries([{"id": "demo", "message": "selected entry"}])
        emitted = []
        tab.message_requested.connect(emitted.append)
        destination = self.root / "readonly.csv"
        destination.mkdir()  # Opening a directory for file write fails without relying on chmod.
        with (
            patch("ui.widgets.journal_tab.ask_yes_no", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(destination), "")),
        ):
            tab.export_button.click()
        self.assertIn("Не удалось сохранить журнал", emitted[-1])
        self.assertEqual(tab.visible_entries[0]["message"], "selected entry")
        self.assertTrue(destination.is_dir())
        destination_zip = self.root / "unwritten.zip"
        with (
            patch("ui.widgets.journal_tab.ask_yes_no", return_value=QMessageBox.StandardButton.Yes),
            patch.object(QFileDialog, "getSaveFileName", return_value=("", "")),
        ):
            tab.archive_button.click()
        self.assertFalse(destination_zip.exists())
        self.assertEqual(tab.visible_entries[0]["message"], "selected entry")


if __name__ == "__main__":
    unittest.main()
