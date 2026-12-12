from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, qVersion  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.database import Database  # noqa: E402
from core.rci import DiagnosticCollector  # noqa: E402
from core.router_status_worker import RouterStatusWorker  # noqa: E402
from core.services.diagnostic_build_info import diagnostic_build_id  # noqa: E402
from core.services.diagnostics_service import DiagnosticsService  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402

FIXTURE_USER = "ExampleOperator42"
FIXTURE_PROFILE = "Synthetic Profile 42"
FIXTURE_IP = "192.0.2.213"
FIXTURE_IPV6 = "2001:db8:4:5::72"
FIXTURE_MAC = "02:11:22:33:44:5b"
FIXTURE_DNS = "fake-unit.example.invalid"
FIXTURE_SECRET = "fake-demo-credential"
FIXTURE_CID = "CIDDEMO619204"
FIXTURE_PATH = r"C:\Users\Demo Folder\Confidential\demo-fw.bin"
FIXTURE_FILE = "sample-hidden.123"
FIXTURE_URL = f"https://{FIXTURE_USER}:{FIXTURE_SECRET}@{FIXTURE_DNS}/rc/123?token=sham-query"
IDENTITIES = (
    FIXTURE_USER,
    FIXTURE_PROFILE,
    FIXTURE_IP,
    FIXTURE_IPV6,
    FIXTURE_MAC,
    FIXTURE_DNS,
    FIXTURE_SECRET,
    FIXTURE_CID,
    FIXTURE_PATH,
    FIXTURE_FILE,
)


def archive_text(path: Path) -> str:
    with ZipFile(path) as z:
        parts = [*z.namelist(), *[z.read(name).decode("utf-8") for name in z.namelist()]]
    return "\n".join(parts).casefold()


class DiagnosticExportPrivacyTests(unittest.TestCase):
    def test_every_export_surface_uses_safe_names_and_removes_known_identities(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            hidden = base / "Personal Fixture Directory" / FIXTURE_FILE
            hidden.parent.mkdir()
            hidden.write_text(
                "\n".join(
                    (
                        f"login={FIXTURE_USER} | profile: {FIXTURE_PROFILE}",
                        f"CID {FIXTURE_CID}",
                        f"auth failed for {FIXTURE_PROFILE} and {FIXTURE_USER}",
                        f"Absolute Windows {FIXTURE_PATH}",
                        r"UNC \\Private-Workstation\Share\Demo User\copy.cfg",
                        "POSIX /home/Private User/work/Demonstration.pdf",
                        "scheme-less name other-keenetic.example.invalid answered",
                        f"IP {FIXTURE_IP}, IPv6=[{FIXTURE_IPV6}], MAC {FIXTURE_MAC}",
                        "IPv4-mapped ::ffff:192.0.2.99 and scope fe80::1234%eth0",
                        "Cisco-style MAC 0211.2233.445c",
                        f"remote {FIXTURE_URL}",
                        r"encoded path C%3A%5CUsers%5CDemo%20Folder%5Cencoded.txt",
                        "Authorization: Bearer AUTHONLYFAKE123",
                        "Cloud Id = ANOTHERCLOUD701",
                        "Username UnlabelledDemoUser",
                        "Профиль «Личные слова из теста»",
                        "Peers 192.0.2.175. fd22:3674:1343:47::16.",
                        "Event kept: HTTP 503",
                    )
                ),
                encoding="utf-8",
            )
            history = base / "operation_history_router_83.jsonl"
            history.write_text(
                json.dumps(
                    {
                        "event": "export",
                        "cloudId": FIXTURE_CID,
                        "password": FIXTURE_SECRET,
                        "username": FIXTURE_USER,
                        "message": f"{FIXTURE_PROFILE} appeared at {FIXTURE_IP}",
                        "traceback": f'ValueError:\n  File "{FIXTURE_PATH}", line 43, in __init__',
                    }
                )
                + "\n[broken old row must not appear]\n",
                encoding="utf-8",
            )

            collector = DiagnosticCollector()
            collector.record_snapshot(
                "show/system",
                {"model": "KN-3711", "name": FIXTURE_PROFILE, "cid": FIXTURE_CID},
            )
            collector.record_snapshot(
                f"https://{FIXTURE_DNS}/private/{FIXTURE_FILE}",
                {"interfaces": {FIXTURE_IP: {"ok": True}, FIXTURE_MAC: {"ok": False}}},
            )
            collector.record_rci_success("show/system")
            collector.record_rci_success(FIXTURE_URL)
            collector.record_event(
                "report",
                f"Profile {FIXTURE_PROFILE} as {FIXTURE_USER}: HTTP 503",
                details={"mac": FIXTURE_MAC, "cid": 758329104, "logged_as": FIXTURE_USER},
            )
            collector.record_connection_attempt(
                {
                    "url": FIXTURE_URL,
                    "status_code": 503,
                    "endpoint": "show/system",
                    "timestamp": "2026-12-11T16:47:12+02:00",
                    "phase": "rci",
                }
            )
            output = collector.create_archive(
                base / "output",
                metadata={
                    "username": FIXTURE_USER,
                    "profile_name": FIXTURE_PROFILE,
                    "cloud-id": FIXTURE_CID,
                },
                application_logs=[hidden, history],
                extra_json_files={
                    f"../../{FIXTURE_FILE}": {"path": FIXTURE_PATH},
                    "router_record.json": {
                        "local_ip": FIXTURE_IP,
                        "keendns": FIXTURE_DNS,
                        "password": FIXTURE_SECRET,
                    },
                },
            )
            flattened = archive_text(output)
            for sensitive in (
                *IDENTITIES,
                "sham-query",
                "Private-Workstation",
                "Private User",
                "Demonstration.pdf",
                "other-keenetic.example.invalid",
                "192.0.2.99",
                "fe80::1234",
                "0211.2233.445c",
                "encoded.txt",
                "authonlyfake123",
                "anothercloud701",
                "broken old row",
                "758329104",
                "UnlabelledDemoUser",
                "Личные слова из теста",
                "192.0.2.175",
                "fd22:3674:1343:47::16",
            ):
                with self.subTest(item=sensitive):
                    self.assertNotIn(sensitive.casefold(), flattened)
            self.assertIn("event kept: http 503", flattened)
            self.assertNotIn("../", flattened)
            with ZipFile(output) as z:
                self.assertIn("attachments/metadata_001.json", z.namelist())
                self.assertIn("snapshots/show_system.json", z.namelist())
                self.assertIn("snapshots/snapshot_002.json", z.namelist())
                self.assertIn("logs/log_001.log", z.namelist())
                self.assertIn("logs/operation_history.jsonl", z.namelist())
                snapshot = json.loads(z.read("snapshots/snapshot_002.json"))
                manifest = json.loads(z.read("manifest.json"))
                self.assertEqual(len(snapshot["interfaces"]), 2)
                self.assertEqual(
                    manifest["statistics"]["rci_success_by_endpoint"]["show/system"], 1
                )
                attempts = json.loads(z.read("connection_attempts.json"))
                self.assertEqual(attempts[0]["timestamp"], "2026-12-11T16:47:12+02:00")
                self.assertEqual(attempts[0]["status_code"], 503)
                self.assertEqual(manifest["qt_version"], qVersion())
                self.assertEqual(manifest["build_id"], diagnostic_build_id())
                self.assertRegex(manifest["build_id"], r"source-sha256:[0-9a-f]{20}")

    def test_binary_symlink_and_truncated_json_lines_are_never_copied_verbatim(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            binary = root / "binary.log"
            binary.write_bytes(b"fixture binary\0hidden secret")
            linked = root / "referenced.log"
            target = root / "target"
            target.write_text("LINK-TARGET-NOT-EVIDENCE", encoding="utf-8")
            try:
                linked.symlink_to(target)
            except (OSError, NotImplementedError):
                linked = binary  # Windows may not allow creating symlinks.
            logs = root / "large.jsonl"
            logs.write_bytes(b'{"issue":"bad timing"}\n' + b'{"log":"trailing-bogus-' + b"x" * 600)
            collector = DiagnosticCollector()
            collector.MAX_LOG_BYTES = 250
            output = collector.create_archive(root / "out", application_logs=[binary, linked, logs])
            text = archive_text(output)
            self.assertIn("bad timing", text)
            self.assertNotIn("trailing-bogus", text)
            self.assertNotIn("link-target-not-evidence", text)
            self.assertNotIn("binary", text)

    def test_compact_and_acronym_private_fields_cannot_leak_into_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            collector = DiagnosticCollector()
            collector.record_snapshot("show/system", {
                "wireguard": {
                    "PRIVATEKEY": "fixture-flat-private-237",
                    "presharedkey": "fixture-flat-preshared-238",
                    "wireguardprivatekey": "fixture-namespaced-private-239",
                },
                "accesstoken": "fixture-flat-token-240",
                "cloudid": "fixture-flat-cloud-241",
                "CID": "fixture-regular-cloud-242",
            })
            output = collector.create_archive(directory)
            text = archive_text(output)
            for number in range(237, 243):
                self.assertNotIn(f"-{number}", text)

    def test_two_automatic_exports_in_same_second_keep_both(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("core.rci.diagnostics.datetime") as clock:
                clock.now.return_value = datetime(2026, 12, 12, 12, 24, tzinfo=timezone.utc)
                first = DiagnosticCollector().create_archive(directory, metadata={"sequence": 1})
                second = DiagnosticCollector().create_archive(directory, metadata={"sequence": 2})
            self.assertNotEqual(first, second)
            for expected, path in enumerate((first, second), 1):
                with ZipFile(path) as archive:
                    self.assertEqual(json.loads(archive.read("manifest.json"))["metadata"]["sequence"], expected)

    def test_failed_export_does_not_expose_partial_archive_or_replace_existing_one(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "previous.zip"
            output.write_bytes(b"original")
            with patch(
                "core.rci.diagnostics.zipfile.ZipFile.writestr", side_effect=OSError("disk full")
            ):
                with self.assertRaises(OSError):
                    DiagnosticCollector().create_archive(output)
            self.assertEqual(output.read_bytes(), b"original")
            self.assertEqual(list(output.parent.iterdir()), [output])


class DiagnosticExportQtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_actual_settings_export_button_produces_anonymized_offline_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db = Database(database_path=root / "fixture.sqlite")
            db.add_router(
                FIXTURE_PROFILE,
                FIXTURE_IP,
                FIXTURE_DNS,
                "auto",
                FIXTURE_USER,
                None,
            )
            settings = QSettings(str(root / "fixture.ini"), QSettings.Format.IniFormat)
            target = root / "test-only" / "synthetic output"
            target.mkdir(parents=True)
            settings.setValue("developer/last_directory", str(target))
            service = DiagnosticsService(
                database=db, history_root=root / "history", logs_root=root / "logs"
            )

            with (
                patch("ui.main_window.Database", return_value=db),
                patch("ui.main_window.create_application_settings", return_value=settings),
                patch.object(RouterStatusWorker, "start"),
                patch(
                    "ui.controllers.router_diagnostics_controller.DiagnosticsService",
                    return_value=service,
                ),
                patch(
                    "ui.controllers.router_diagnostics_controller.QFileDialog.getExistingDirectory",
                    return_value=str(target),
                ),
                patch(
                    "ui.controllers.router_diagnostics_controller.QMessageBox.information"
                ) as complete,
            ):
                window = MainWindow()
                window.show()
                try:
                    window.workspace.group.button(4).click()
                    window.developer_mode_checkbox.setChecked(True)
                    self.assertTrue(window.create_diagnostic_button.isEnabled())
                    window.create_diagnostic_button.click()
                    complete.assert_called_once()
                    archives = list(target.glob("*.zip"))
                    self.assertEqual(len(archives), 1)
                    combined = archive_text(archives[0])
                    for private in (
                        FIXTURE_PROFILE,
                        FIXTURE_USER,
                        FIXTURE_IP,
                        FIXTURE_DNS,
                        str(target),
                    ):
                        self.assertNotIn(private.casefold(), combined)
                    self.assertIn('"qt_version"', combined)
                    self.assertIn('"build_id"', combined)
                    self.assertIn("offline", combined)
                finally:
                    window._shutdown_ready = True
                    window.close()
                    self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
