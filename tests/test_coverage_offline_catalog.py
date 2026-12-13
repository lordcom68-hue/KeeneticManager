from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.services.firmware_catalog_service import FirmwareCatalogService
from core.services.firmware_inspection_service import FirmwareInspectionService
from test_firmware_inspection_service import build_uimage


class OfflineFirmwareCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = FirmwareCatalogService(path=self.root / "source.json")
        self.target = FirmwareCatalogService(path=self.root / "target.json")
        self.export_path = self.root / "portable.json"

    def inspect(self, name: str, version: bytes = b"5.01.C.2.0-2"):
        path = self.root / name
        path.write_bytes(build_uimage(version=version, ported=False))
        return FirmwareInspectionService.inspect(path)

    def test_merge_matching_hash_adopts_only_report_without_displacing_local_file(self) -> None:
        local = self.inspect("local-copy.bin")
        source = self.inspect("source-copy.bin")
        self.assertEqual(local.sha256, source.sha256)
        original = self.target.upsert_inspection(local)
        report = FirmwareInspectionService.check_for_router(
            source,
            router_name="private source profile",
            router_model="KN-2311",
            current_version="5.01.C.1.0-0",
        )
        self.assertIsNotNone(original)
        self.assertIsNotNone(self.source.record_router_check(report))
        self.assertTrue(self.source.export_to_file(self.export_path))

        first_import = self.target.import_from_file(self.export_path)
        second_import = self.target.import_from_file(self.export_path)
        self.assertTrue(first_import.success)
        self.assertEqual(
            (first_import.imported, first_import.updated, first_import.skipped), (0, 1, 0)
        )
        self.assertTrue(second_import.success)
        self.assertEqual(
            (second_import.imported, second_import.updated, second_import.skipped), (0, 0, 1)
        )

        (retained,) = self.target.list_records()
        self.assertEqual(retained.inspection.file_path, local.file_path)
        self.assertEqual(retained.record_source, "local_analysis")
        self.assertEqual(retained.file_state, "available")
        self.assertEqual(retained.last_router_check.verdict, "matching_update")
        self.assertNotIn("private source profile", self.target.path.read_text(encoding="utf-8"))
        self.assertNotIn(source.file_path, self.target.path.read_text(encoding="utf-8"))

    def test_failed_atomic_replace_preserves_original_catalog_and_discards_temp(self) -> None:
        local = self.inspect("local.bin")
        candidate = self.inspect("candidate.bin", b"5.01.C.3.0-1")
        self.target.upsert_inspection(local)
        self.source.upsert_inspection(candidate)
        self.assertTrue(self.source.export_to_file(self.export_path))
        before = self.target.path.read_bytes()
        export_before = self.export_path.read_bytes()
        replace = Path.replace

        def prevent_only_target_replacement(path: Path, destination: Path):
            if destination == self.target.path:
                raise PermissionError("fixture: target busy")
            return replace(path, destination)

        with patch.object(Path, "replace", prevent_only_target_replacement):
            failed = self.target.import_from_file(self.export_path)
        self.assertFalse(failed.success)
        self.assertEqual((failed.imported, failed.updated, failed.skipped), (0, 0, 0))
        self.assertIn("Не удалось сохранить", failed.errors[0])
        self.assertFalse(self.target.path.with_suffix(".json.tmp").exists())
        self.assertEqual(self.target.path.read_bytes(), before)
        self.assertEqual(self.export_path.read_bytes(), export_before)
        self.assertEqual([record.sha256 for record in self.target.list_records()], [local.sha256])

        rescued = self.target.import_from_file(self.export_path)
        self.assertTrue(rescued.success)
        self.assertEqual(rescued.imported, 1)
        self.assertEqual(
            {item.sha256 for item in self.target.list_records()},
            {
                local.sha256,
                candidate.sha256,
            },
        )

    def test_bad_import_structure_cannot_replace_existing_catalog(self) -> None:
        local = self.inspect("original.bin")
        self.target.upsert_inspection(local)
        original_bytes = self.target.path.read_bytes()
        for payload, expected in (
            (None, "Корневой элемент"),
            ({"schema_version": {}, "records": []}, "Версия схемы"),
            ({"schema_version": 2, "records": []}, "Версия схемы"),
            ({"schema_version": 1, "records": {}}, "список records"),
        ):
            with self.subTest(payload=payload):
                if isinstance(payload, dict):
                    payload["format"] = FirmwareCatalogService.EXPORT_FORMAT
                self.export_path.write_text(json.dumps(payload), encoding="utf-8")
                result = self.target.import_from_file(self.export_path)
                self.assertFalse(result.success)
                self.assertIn(expected, result.errors[0])
                self.assertEqual(self.target.path.read_bytes(), original_bytes)
        (retained,) = self.target.list_records()
        self.assertEqual(retained.sha256, local.sha256)


if __name__ == "__main__":
    unittest.main()
