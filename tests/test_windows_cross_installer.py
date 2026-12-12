from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.build_windows_cross import PACKAGING, build_installer, complete_imports, output_paths


class CrossInstallerTests(unittest.TestCase):
    def test_template_checks_same_directory_in_interactive_and_silent_install(self) -> None:
        template = (PACKAGING / "setup.nsi.in").read_text(encoding="utf-8")
        self.assertIn("MUI_PAGE_DIRECTORY", template)
        self.assertIn("MUI_PAGE_CUSTOMFUNCTION_LEAVE DirectoryLeave", template)
        self.assertIn('GetDriveTypeW', template)
        install = template.split('Section "Keenetic Manager Preview"', 1)[1]
        self.assertLess(install.index("Call CheckDestination"), install.index('File /r'))
        self.assertLess(install.index("Call CheckAppClosed"), install.index('File /r'))
        uninstall = template.split("Function un.onInit", 1)[1].split("FunctionEnd", 1)[0]
        self.assertIn("StrCmp $INSTDIR $RegisteredDir 0 reject", uninstall)
        self.assertIn("Call un.CheckAppClosed", uninstall)
        self.assertNotIn("StrCpy $INSTDIR", uninstall)
        self.assertIn("0x400", template)
        self.assertNotIn("RMDir /r", template)

    def test_fresh_install_accepts_a_path_that_is_not_yet_created(self) -> None:
        template = (PACKAGING / "setup.nsi.in").read_text(encoding="utf-8")
        path_guard = template.split("CheckSafePaths\n", 1)[1].split("FunctionEnd", 1)[0]
        self.assertNotIn('GetFullPathName $INSTDIR', path_guard)
        self.assertIn("kernel32::GetFullPathNameW", path_guard)
        self.assertIn("IntCmp $4 ${NSIS_MAX_STRLEN} reject 0 reject", path_guard)
        self.assertLess(path_guard.index("GetFullPathNameW"), path_guard.index("GetDriveTypeW"))
        self.assertLess(path_guard.index("GetDriveTypeW"), path_guard.index("CheckTrackedPath"))
        verifier = PACKAGING.parents[1] / "tools" / "verify_windows_cross.ps1"
        smoke = verifier.read_text(encoding="utf-8")
        self.assertNotIn("New-Item -ItemType Directory -Path $installed ", smoke)
        self.assertIn("The fresh-install target must not exist yet.", smoke)

    def test_desktop_shortcut_is_opt_in_and_only_owned_links_are_removed(self) -> None:
        template = (PACKAGING / "setup.nsi.in").read_text(encoding="utf-8")
        page = template.split("MUI_PAGE_INSTFILES", 1)[1].split("MUI_PAGE_FINISH\n", 1)[0]
        self.assertIn("MUI_FINISHPAGE_SHOWREADME_NOTCHECKED", page)
        self.assertIn("MUI_FINISHPAGE_SHOWREADME_FUNCTION CreateDesktopShortcut", page)
        create = template.split("Function CreateDesktopShortcut\n", 1)[1].split("FunctionEnd", 1)[0]
        self.assertIn("IfSilent done", create)
        self.assertIn("CopyFileW(w r1, w r0, i 1)", create)
        self.assertLess(create.index("CopyFileW"), create.index("WriteRegStr"))
        remove = template.split("Function un.RemoveDesktopShortcut\n", 1)[1].split("FunctionEnd", 1)[0]
        delete = remove.index('Delete "$0"')
        self.assertLess(remove.index('ReadRegStr'), delete)
        self.assertLess(remove.index('StrCmpS $2 "${DESKTOP_LINK_DESCRIPTION}"'), delete)
        self.assertLess(remove.index('${IShellLink::GetPath}'), delete)
        uninstall = template.split('Section "Uninstall"', 1)[1]
        self.assertLess(uninstall.index('Call un.RemoveDesktopShortcut'), uninstall.index('DeleteRegKey'))
        inno = (PACKAGING.parent / "KeeneticManager.iss").read_text(encoding="utf-8")
        self.assertRegex(inno, r'(?m)^Name: "desktopicon";.*Flags: unchecked$')

    def test_generator_checks_parents_before_files_and_deletes_only_payload(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            payload = root / "payload"
            nested = payload / "runtime" / "Lib"
            nested.mkdir(parents=True)
            for part in (payload / "KeeneticManager.exe", nested / "fixture.pyd"):
                part.touch()
            with (
                patch("tools.build_windows_cross.find_tool", return_value="makensis"),
                patch("tools.build_windows_cross.subprocess.run") as compile_nsis,
            ):
                build_installer(root, payload, root / "Setup.exe", "1.1.0-rc2", "makensis")
            compile_nsis.assert_called_once()
            content = (root / "setup.nsi").read_text(encoding="utf-8-sig")
            first = content.index('CheckTrackedPath "$INSTDIR\\runtime" 16 reject')
            second = content.index('CheckTrackedPath "$INSTDIR\\runtime\\Lib" 16 reject')
            third = content.index('CheckTrackedPath "$INSTDIR\\runtime\\Lib\\fixture.pyd" 0 reject')
            self.assertLess(first, second)
            self.assertLess(second, third)
            self.assertIn('Delete "$INSTDIR\\runtime\\Lib\\fixture.pyd"', content)
            self.assertIn('RMDir "$INSTDIR\\runtime\\Lib"', content)
            self.assertNotIn('RMDir /r', content)

    def test_pe_check_completes_transitive_imports_and_accepts_windows_api_sets(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            payload, wheel = root / "payload", root / "wheel"
            payload.mkdir()
            wheel.mkdir()
            (payload / "main.exe").touch()
            for name in ("QtTest.dll", "QtDependency.dll"):
                (wheel / name).write_bytes(name.encode())
            imports = {
                "main.exe": {"qttest.dll", "kernel32.dll", "api-ms-win-core-path-l1-1-0.dll"},
                "QtTest.dll": {"qtdependency.dll", "dwmapi.dll"},
                "QtDependency.dll": {"ole32.dll"},
            }
            target = payload / "qt"
            with patch("tools.build_windows_cross.pe_imports", side_effect=lambda path: imports[path.name]):
                complete_imports(payload, wheel, target)
            self.assertEqual({p.name for p in target.iterdir()}, {"QtTest.dll", "QtDependency.dll"})

    def test_pe_check_refuses_missing_non_system_imports(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            payload = Path(d)
            (payload / "main.exe").touch()
            with (
                patch("tools.build_windows_cross.pe_imports", return_value={"kernel32.dll", "absent.dll"}),
                self.assertRaisesRegex(ValueError, r"absent\.dll.*main\.exe"),
            ):
                complete_imports(payload, payload / "unavailable-wheel", payload / "qt")

    def test_portable_configuration_cannot_enter_the_install_payload(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "portable.flag").touch()
            with self.assertRaisesRegex(ValueError, "Unsafe payload path"):
                output_paths(Path(d))


if __name__ == "__main__":
    unittest.main()
