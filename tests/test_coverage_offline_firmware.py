from __future__ import annotations

import hashlib
import json
import lzma
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from core.services.firmware_inspection_service import (
    FirmwareInspectionCancelled,
    FirmwareInspectionError,
    FirmwareInspectionResult,
    FirmwareInspectionService,
)
from test_firmware_inspection_service import build_fdt, build_squashfs_header, build_uimage


class OfflineFirmwareInspectionTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)

    def inspect(self, name: str, data: bytes, **kwargs: object) -> FirmwareInspectionResult:
        path = self.directory / name
        path.write_bytes(data)
        result = FirmwareInspectionService.inspect(path, **kwargs)
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(result.sha256, hashlib.sha256(data).hexdigest().upper())
        return result

    def test_compressed_rootfs_supplies_version_models_and_evidence(self) -> None:
        image = build_uimage(model=b"sample", version=b"", ported=False, endpoints=b"")
        header_pos = image.index(b"hsqs")
        header = bytearray(build_squashfs_header())
        xz_payload = lzma.compress(
            b"KN-3711 5.02.C.10.0-1\0KN-2311 5.02.C.2.0-9\0show/system show/sc/mws/wlan show/log\0"
        )
        struct.pack_into("<Q", header, 40, len(header) + len(xz_payload))
        fixture = image[:header_pos] + header + xz_payload
        progress = []
        result = self.inspect(
            "rootfs.bin", fixture, progress=lambda value, label: progress.append((value, label))
        )

        self.assertEqual(result.compatible_models, ("KN-2311", "KN-3711"))
        self.assertEqual(result.firmware_version, "5.02.C.10.0-1")
        self.assertEqual(result.discovered_versions, ("5.02.C.2.0-9", "5.02.C.10.0-1"))
        self.assertEqual(result.rootfs.offset, header_pos)
        self.assertEqual(result.rootfs.bytes_used, len(header) + len(xz_payload))
        self.assertTrue(result.integrity_valid)
        self.assertEqual(result.capability_profile.wifi_management_mode, "mws")
        self.assertEqual(result.capability_profile.confidence, "high")
        features = {entry.key: entry.state for entry in result.capability_profile.features}
        self.assertEqual(features["wifi_management"], "confirmed")
        self.assertEqual(features["system_log"], "confirmed")
        self.assertEqual(features["clients"], "unknown")
        self.assertIn("show/sc/mws/wlan", result.capability_profile.discovered_rci_endpoints)
        self.assertTrue(any("SquashFS: 1 из 1" in label for _, label in progress))
        self.assertEqual([n for n, _ in progress], sorted(n for n, _ in progress))
        self.assertEqual(progress[-1][0], 100)
        self.assertEqual(
            FirmwareInspectionResult.from_dict(json.loads(json.dumps(result.to_dict()))), result
        )

    def test_unknown_evidence_is_not_reported_as_a_supported_router(self) -> None:
        image = build_uimage(model=b"generic", version=b"", ported=False, endpoints=b"")
        fixture = image[: image.index(b"hsqs")]
        result = self.inspect("local-draft.bin", fixture)

        self.assertEqual(result.origin, "unverified")
        self.assertEqual(result.internal_model, "")
        self.assertEqual(result.firmware_version, "")
        self.assertIsNone(result.rootfs)
        self.assertEqual(result.capability_profile.wifi_management_mode, "monitoring")
        self.assertEqual(result.capability_profile.confidence, "low")
        self.assertIn("Внутренний идентификатор модели не найден.", result.warnings)
        self.assertIn("Версию KeeneticOS не удалось определить.", result.warnings)
        self.assertIn("Корневая файловая система SquashFS не найдена.", result.warnings)
        self.assertTrue(any("draft" in warning for warning in result.warnings))
        report = FirmwareInspectionService.check_for_router(
            result, router_name="", router_model="KN-3711", current_version="неизвестна"
        )
        self.assertEqual(report.verdict, "indeterminate")
        self.assertEqual(report.router_name, "Выбранный роутер")
        statuses = {item.key: item.status for item in report.checks}
        self.assertEqual(
            statuses,
            {
                "integrity": "passed",
                "model": "unknown",
                "version": "unknown",
                "wifi_mode": "unknown",
                "origin": "unknown",
            },
        )

    def test_fit_crc32_reports_checked_and_invalid_independently_of_model(self) -> None:
        kernel = b"synthetic offline firmware metadata"
        nodes = [
            ("/images/kernel@1", [("data", kernel), ("arch", b"arm\0")]),
            (
                "/images/kernel@1/hash@1",
                [
                    ("algo", b"crc32\0"),
                    ("value", struct.pack(">I", zlib.crc32(kernel))),
                ],
            ),
            ("/images/kernel@1/hash@2", [("algo", b"unknown\0"), ("value", b"zero")]),
        ]
        image = build_fdt(nodes) + b"KN-3711 4.03.C.4.0-1\0show/system\0"
        valid = self.inspect("valid-fit.bin", image)
        invalid = self.inspect("modified-fit.bin", image.replace(b"synthetic", b"alteredXX", 1))

        self.assertEqual(valid.architecture, "ARM")
        self.assertEqual(valid.internal_model, "KN-3711")
        self.assertTrue(valid.integrity_checked)
        self.assertTrue(valid.integrity_valid)
        self.assertTrue(invalid.integrity_checked)
        self.assertFalse(invalid.integrity_valid)
        self.assertEqual(valid.capability_profile.wifi_management_mode, "legacy")
        self.assertEqual(valid.capability_profile.confidence, "medium")
        self.assertEqual(
            FirmwareInspectionService.compare(valid, invalid).verdict, "invalid_integrity"
        )

    def test_compare_separates_identical_bytes_different_builds_downgrade_and_model(self) -> None:
        newer_bytes = build_uimage(version=b"5.02.C.10.0-1", ported=False)
        older_bytes = build_uimage(version=b"5.02.C.2.0-9", ported=True)
        newer = self.inspect("newer.bin", newer_bytes)
        duplicate = self.inspect("duplicate.bin", newer_bytes)
        older = self.inspect("older.bin", older_bytes)
        same_version = self.inspect("other-build.bin", newer_bytes + b"local build info")
        other_model = self.inspect("other-model.bin", build_uimage(model=b"KN-3711"))

        identical = FirmwareInspectionService.compare(newer, duplicate)
        self.assertEqual(identical.verdict, "identical")
        self.assertFalse(any(field.changed for field in identical.fields))
        downgraded = FirmwareInspectionService.compare(newer, older)
        self.assertEqual(downgraded.verdict, "same_model_downgrade")
        self.assertTrue(any("Понижение" in item for item in downgraded.warnings))
        self.assertTrue(any("портирования" in item for item in downgraded.warnings))
        revised = FirmwareInspectionService.compare(newer, same_version)
        self.assertEqual(revised.verdict, "same_model_build")
        self.assertEqual(
            {field.key for field in revised.fields if field.changed}, {"sha256", "size"}
        )
        self.assertEqual(
            FirmwareInspectionService.compare(newer, other_model).verdict, "model_mismatch"
        )
        for current, verdict in (
            ("5.02.C.10.0-1", "matching_same_version"),
            ("5.02.C.12.0-1", "matching_downgrade"),
            ("unknown", "matching_unknown_version"),
        ):
            with self.subTest(current=current):
                report = FirmwareInspectionService.check_for_router(
                    older if verdict != "matching_same_version" else newer,
                    router_name="Sample",
                    router_model="KN-2311",
                    current_version=current,
                    router_wifi_mode="mws",
                )
                self.assertEqual(report.verdict, verdict)
                self.assertEqual(report.to_dict()["checks"][0]["status"], "passed")

    def test_missing_short_unrecognized_and_oversized_files_fail_explicitly(self) -> None:
        with self.assertRaisesRegex(FirmwareInspectionError, "не найден"):
            FirmwareInspectionService.inspect(self.directory / "absent.bin")
        for name, data, message in (
            ("short.bin", b"incomplete", "слишком мал"),
            ("not-an-image.bin", b"plain text" * 16, "Формат не распознан"),
            ("too-large.bin", b"plain text" * 64, "безопасный предел"),
        ):
            with self.subTest(name=name):
                path = self.directory / name
                path.write_bytes(data)
                with (
                    patch.object(FirmwareInspectionService, "MAX_FILE_SIZE", 512),
                    self.assertRaisesRegex(FirmwareInspectionError, message),
                ):
                    FirmwareInspectionService.inspect(path)
                self.assertEqual(path.read_bytes(), data)

    def test_cancellation_during_processing_never_finishes_or_writes_the_image(self) -> None:
        source = self.directory / "interrupt.bin"
        fixture = build_uimage()
        source.write_bytes(fixture)
        milestones = []

        with self.assertRaises(FirmwareInspectionCancelled):
            FirmwareInspectionService.inspect(
                source,
                cancelled=lambda: bool(milestones and milestones[-1] >= 20),
                progress=lambda value, _label: milestones.append(value),
            )

        self.assertEqual(source.read_bytes(), fixture)
        self.assertIn(20, milestones)
        self.assertNotIn(100, milestones)


if __name__ == "__main__":
    unittest.main()
