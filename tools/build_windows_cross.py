"""Package the isolated Windows x64 preview, using preloaded Windows dependencies."""

from __future__ import annotations

import argparse
import ast
import hashlib
import os
from email import message_from_bytes
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging" / "cross_windows"
PYTHON_EMBED_SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
APP_DIRS = ("core", "ui", "assets")
PYTHON_MODULES = (
    "requests", "certifi", "charset_normalizer", "idna", "urllib3", "keyring", "jaraco",
    "more_itertools", "win32ctypes", "smbclient", "smbprotocol", "cryptography", "cffi",
    "pycparser", "spnego", "sspilib",
)
DISTRIBUTIONS = {
    "pyside6", "pyside6-essentials", "pyside6-addons", "shiboken6", "requests", "certifi",
    "charset-normalizer", "idna", "urllib3", "keyring", "jaraco-classes", "jaraco-context",
    "jaraco-functools", "more-itertools", "pywin32-ctypes", "smbprotocol", "cryptography",
    "cffi", "pycparser", "pyspnego", "sspilib",
}
QT_EXTENSIONS = {"QtCore", "QtGui", "QtNetwork", "QtSvg", "QtWidgets"}
QT_PLUGINS = {
    "platforms": ("qwindows.dll", "qminimal.dll", "qoffscreen.dll"),
    "styles": ("qmodernwindowsstyle.dll",),
    "imageformats": ("qsvg.dll", "qjpeg.dll", "qgif.dll", "qico.dll", "qwebp.dll"),
    "iconengines": ("qsvgicon.dll",),
    "tls": ("qschannelbackend.dll", "qcertonlybackend.dll"),
    "networkinformation": ("qnetworklistmanager.dll",),
}
PE_SUFFIXES = {".dll", ".pyd", ".exe"}
# Windows components used by the supported x64 package. A new dependency
# must either ship with the app or be verified as a Windows component.
WINDOWS_SYSTEM_DLLS = frozenset("""
    advapi32.dll authz.dll bcrypt.dll bcryptprimitives.dll comdlg32.dll
    crypt32.dll d3d11.dll d3d12.dll d3d9.dll d3dcompiler_47.dll dnsapi.dll
    dwmapi.dll dwrite.dll dxgi.dll gdi32.dll icuuc.dll imagehlp.dll imm32.dll
    iphlpapi.dll kernel32.dll mpr.dll mscms.dll msvcrt.dll ncrypt.dll
    netapi32.dll ntdll.dll ole32.dll oleaut32.dll propsys.dll rpcrt4.dll
    secur32.dll setupapi.dll shell32.dll shlwapi.dll uiautomationcore.dll
    user32.dll userenv.dll uxtheme.dll version.dll winhttp.dll winmm.dll
    ws2_32.dll wtsapi32.dll
""".split())
WINDOWS_API_SET = re.compile(r"(?:api|ext)-ms-win-[a-z0-9-]+\.dll")
OMIT_SUFFIXES = {".pyc", ".pyo", ".pth", ".db", ".sqlite", ".sqlite3"}
OMIT_NAMES = {"__pycache__", ".env", "settings.ini"}
OMIT_METADATA = {"RECORD", "REQUESTED", "INSTALLER", "direct_url.json"}


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def distribution_pins() -> dict[str, str]:
    pins = {}
    for line in (ROOT / "constraints-release.txt").read_text(encoding="utf-8").splitlines():
        if "==" in line and not line.startswith("#"):
            name, version = line.split("==", 1)
            if normalized(name) in DISTRIBUTIONS:
                pins[normalized(name)] = version
    if set(pins) != DISTRIBUTIONS:
        raise ValueError(f"Missing exact dependency pins: {DISTRIBUTIONS - pins.keys()}")
    return pins


def product_version() -> str:
    tree = ast.parse((ROOT / "core/app_version.py").read_text(encoding="utf-8"))
    version = next(
        ast.literal_eval(node.value) for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "APP_VERSION" for t in node.targets)
    )
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+-rc\d+", version):
        raise ValueError("This isolated Preview package expects an RC version")
    return version


def copy_file(src: Path, dst: Path) -> None:
    if src.is_symlink() or not src.is_file():
        raise ValueError(f"Expected a normal input file: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def copy_tree(src: Path, dst: Path, *, metadata: bool = False) -> None:
    if src.is_symlink() or not src.is_dir():
        raise ValueError(f"Missing input directory: {src}")
    for file in sorted(src.rglob("*")):
        if file.is_symlink():
            raise ValueError(f"Unexpected symlink in input: {file}")
        if not file.is_file() or any(p in OMIT_NAMES for p in file.relative_to(src).parts):
            continue
        if file.suffix.lower() in OMIT_SUFFIXES or (metadata and file.name in OMIT_METADATA):
            continue
        copy_file(file, dst / file.relative_to(src))


def assemble_app(payload: Path) -> None:
    app = payload / "app"
    for directory in APP_DIRS:
        copy_tree(ROOT / directory, app / directory)
    copy_file(ROOT / "main.py", app / "main.py")
    for name in ("release_profile.json", "start_preview.pyw"):
        copy_file(PACKAGING / name, app / name)


def install_embedded_python(archive: Path, runtime: Path) -> None:
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != PYTHON_EMBED_SHA256:
            raise ValueError("Use the official CPython 3.14.11 x64 embeddable distribution")
    runtime.mkdir(exist_ok=False)
    with zipfile.ZipFile(archive) as z:
        for name in z.namelist():
            if not re.fullmatch(r"[\w.-]+", name):
                raise ValueError(f"Unsafe member in CPython zip: {name}")
            (runtime / name).write_bytes(z.read(name))
    (runtime / "python314._pth").write_bytes(
        b"python314.zip\r\n.\r\nLib\\site-packages\r\n..\\app\r\n"
    )


def install_windows_dependencies(wheels: Path, packages: Path, pins: dict[str, str]) -> None:
    found = set()
    for dist in sorted(wheels.glob("*.dist-info")):
        meta = message_from_bytes((dist / "METADATA").read_bytes())
        name = normalized(meta["Name"])
        if name in pins:
            if name in found or meta["Version"] != pins[name]:
                raise ValueError(f"Duplicate or unexpected dependency: {dist.name}")
            found.add(name)
            copy_tree(dist, packages / dist.name, metadata=True)
    if found != DISTRIBUTIONS:
        raise ValueError(f"Missing Windows wheels: {DISTRIBUTIONS - found}")

    for module in PYTHON_MODULES:
        copy_tree(wheels / module, packages / module)
    for p in sorted(wheels.glob("*.pyd")):
        copy_file(p, packages / p.name)

    shiboken = packages / "shiboken6"
    for f in sorted((wheels / "shiboken6").iterdir()):
        if f.is_file() and f.suffix.lower() in {".py", ".pyd", ".dll"}:
            copy_file(f, shiboken / f.name)

    qt = packages / "PySide6"
    qt_source = wheels / "PySide6"
    for f in sorted(qt_source.iterdir()):
        include = f.suffix in {".py", ".json"} or (f.suffix == ".pyd" and f.stem in QT_EXTENSIONS)
        if f.is_file() and include:
            copy_file(f, qt / f.name)
    for extension in sorted(QT_EXTENSIONS):
        if not (qt / (extension + ".pyd")).is_file():
            raise ValueError(f"The Windows Qt extension is missing: {extension}")
    copy_tree(qt_source / "support", qt / "support")
    for kind, names in QT_PLUGINS.items():
        for name in names:
            relative = Path("plugins", kind, name)
            copy_file(qt_source / relative, qt / relative)
    for name in ("qtbase_ru.qm", "qtbase_uk.qm"):
        relative = Path("translations", name)
        if (qt_source / relative).is_file():
            copy_file(qt_source / relative, qt / relative)
    copy_file(qt_source / "opengl32sw.dll", qt / "opengl32sw.dll")


def pe_imports(file: Path) -> set[str]:
    import pefile

    with pefile.PE(str(file), fast_load=True) as pe:
        if pe.FILE_HEADER.Machine != 0x8664:
            raise ValueError(f"Expected Windows x64 executable: {file}")
        tables = ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT")
        pe.parse_data_directories([pefile.DIRECTORY_ENTRY["IMAGE_" + t] for t in tables])
        return {
            row.dll.decode("ascii").casefold()
            for table in tables for row in getattr(pe, table, [])
        }


def complete_imports(payload: Path, qt_source: Path, qt_target: Path) -> None:
    available = {f.name.casefold(): f for f in sorted(qt_source.glob("*.dll"))}
    scanned: dict[Path, set[str]] = {}
    while True:
        added = False
        for file in sorted(payload.rglob("*")):
            if not file.is_file() or file.suffix.lower() not in PE_SUFFIXES or file in scanned:
                continue
            names = scanned[file] = pe_imports(file)
            for name in sorted(names):
                src = available.get(name)
                if src and not (qt_target / src.name).exists():
                    copy_file(src, qt_target / src.name)
                    added = True
        if not added:
            break
    bundled = {file.name.casefold() for file in scanned}
    missing = sorted({
        f"{name} (required by {file.relative_to(payload).as_posix()})"
        for file, names in scanned.items()
        for name in names - bundled - WINDOWS_SYSTEM_DLLS
        if not WINDOWS_API_SET.fullmatch(name)
    })
    if missing:
        raise ValueError("Unbundled Windows import: " + "; ".join(missing))
    print(f"Windows x64 executable/DLL imports checked: {len(scanned)}", flush=True)


def template(name: str, values: dict[str, str]) -> str:
    text = (PACKAGING / name).read_text(encoding="utf-8")
    return re.sub(r"@([A-Z_]+)@", lambda match: values[match.group(1)], text)


def find_tool(executable: str) -> str:
    path = shutil.which(executable)
    if path is None:
        raise ValueError(f"Tool not available: {executable}")
    return str(Path(path).resolve())


def build_launcher(cwd: Path, payload: Path, version: str, args: argparse.Namespace) -> None:
    resource = {"VERSION": version}
    nums = version.split("-")[0].split(".") + ["0"]
    resource["NUMERIC_DOTS"] = ".".join(nums)
    resource["NUMERIC_COMMAS"] = ",".join(nums)
    for name in ("launcher.rc", "launcher.manifest"):
        (cwd / name).write_text(template(name + ".in", resource), encoding="utf-8")
    copy_file(ROOT / "assets/keenetic_manager.ico", cwd / "keenetic_manager.ico")
    copy_file(PACKAGING / "launcher.c", cwd / "launcher.c")
    gcc, windres = find_tool(args.gcc), find_tool(args.windres)
    env = os.environ | {"PATH": str(Path(gcc).parent) + os.pathsep + os.environ.get("PATH", "")}
    subprocess.run(
        [windres, "--preprocessor", gcc, "--preprocessor-arg=-E", "--preprocessor-arg=-xc",
         "--preprocessor-arg=-DRC_INVOKED", "launcher.rc", "launcher-res.o"],
        cwd=cwd, env=env, check=True,
    )
    subprocess.run(
        [gcc, "-Os", "-Wall", "-Wextra", "-s", "-municode", "-mwindows",
         "-Wl,--no-insert-timestamp", "launcher.c", "launcher-res.o",
         "-o", str(payload / "KeeneticManager.exe")],
        cwd=cwd, env=env, check=True,
    )


def write_notices(payload: Path, version: str, qt: str) -> None:
    notices = payload / "THIRD-PARTY"
    copy_tree(PACKAGING / "notices", notices)
    (notices / "COMPONENTS.txt").write_text(
        template(
            "components.txt.in",
            {"VERSION": version, "QT_VERSION": qt, "QT_SERIES": qt.rsplit(".", 1)[0]},
        ),
        encoding="utf-8",
    )
    (payload / "ПРОЧИТАЙ.txt").write_text(
        template("readme.txt.in", {"VERSION": version}), encoding="utf-8-sig", newline="\r\n"
    )


def output_paths(payload: Path) -> tuple[list[Path], list[Path]]:
    files, dirs = [], []
    for file in sorted(payload.rglob("*")):
        relative = file.relative_to(payload)
        if (
            file.is_symlink()
            or any(not re.fullmatch(r"[\w. +@=-]+", part) for part in relative.parts)
            or file.name in {"portable.flag", "portable_profile.json", "settings.ini", ".env"}
            or file.suffix.lower() in OMIT_SUFFIXES
        ):
            raise ValueError(f"Unsafe payload path: {relative}")
        (dirs if file.is_dir() else files).append(relative)
    if len(set(p.as_posix().casefold() for p in files + dirs)) != len(files) + len(dirs):
        raise ValueError("Case-insensitive filename collision in the Windows payload")
    return files, dirs


def build_installer(cwd: Path, payload: Path, output: Path, version: str, compiler: str) -> None:
    files, dirs = output_paths(payload)

    def nsis_path(path: Path) -> str:
        return '"$INSTDIR\\' + "\\".join(path.parts) + '"'

    def check_paths() -> str:
        parents_first = sorted(dirs, key=lambda p: (len(p.parts), p))
        return "\n".join(
            f"    !insertmacro CheckTrackedPath {nsis_path(p)} {kind} reject"
            for entries, kind in ((parents_first, 16), (files, 0))
            for p in entries
        )

    for path in (payload, output, ROOT / "assets/keenetic_manager.ico"):
        if any(c in str(path) for c in ("\"", "$", "\n", "\r")):
            raise ValueError("Choose a path without quotation, dollar or newline characters")
    remove_files = [f"  Delete {nsis_path(p)}" for p in files]
    remove_dirs = [
        f"  RMDir {nsis_path(p)}"
        for p in sorted(dirs, key=lambda p: (len(p.parts), p), reverse=True)
    ]
    # Leave room for the longest shipped filename under classic Win32 path APIs.
    max_relative = max((len(p.as_posix()) for p in files), default=0)
    max_install_path = 259 - 1 - max_relative
    (cwd / "setup.nsi").write_text(
        template(
            "setup.nsi.in",
            {"VERSION": version, "NUMERIC_DOTS": version.split("-")[0] + ".0",
             "PAYLOAD": str(payload), "OUTPUT": str(output),
             "ICON": str(ROOT / "assets/keenetic_manager.ico"),
             "UNINSTALL_FILES": "\n".join(remove_files), "UNINSTALL_DIRS": "\n".join(remove_dirs),
             "CHECK_PATHS": check_paths(), "MAX_INSTALL_PATH": str(max_install_path)},
        ),
        encoding="utf-8-sig",
    )
    subprocess.run([find_tool(compiler), "-V3", str(cwd / "setup.nsi")], check=True)


def build_portable(payload: Path, output: Path) -> None:
    prefix = output.stem + "/"
    files, _ = output_paths(payload)
    with zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in files:
            info = zipfile.ZipInfo(prefix + f.as_posix())
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, (payload / f).read_bytes())
        for f in ("portable.flag", "portable_profile.json"):
            info = zipfile.ZipInfo(prefix + f)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, (PACKAGING / f).read_bytes())
    with zipfile.ZipFile(output) as z:
        if z.testzip() is not None or len(z.namelist()) != len(files) + 2:
            raise ValueError("Portable ZIP failed verification")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-requirements", action="store_true", help="print pinned wheels")
    parser.add_argument("--python-embed", type=Path, help="official Python x64 embeddable ZIP")
    parser.add_argument("--wheel-tree", type=Path, help="expanded win_amd64 pip --target directory")
    parser.add_argument("--output", type=Path, help="new output directory")
    parser.add_argument("--gcc", default=os.getenv("CC", "x86_64-w64-mingw32-gcc"))
    parser.add_argument("--windres", default=os.getenv("WINDRES", "x86_64-w64-mingw32-windres"))
    parser.add_argument("--makensis", default="makensis")
    args = parser.parse_args()
    pins = distribution_pins()
    if args.runtime_requirements:
        print("\n".join(f"{key}=={value}" for key, value in sorted(pins.items())))
        return
    if not (args.python_embed and args.wheel_tree and args.output):
        parser.error("Building requires --python-embed, --wheel-tree and --output")
    version = product_version()
    out = args.output.resolve()
    out.mkdir(parents=True)
    payload = out / "payload"
    payload.mkdir()
    assemble_app(payload)
    runtime = payload / "runtime"
    install_embedded_python(args.python_embed, runtime)
    packages = runtime / "Lib/site-packages"
    install_windows_dependencies(args.wheel_tree, packages, pins)
    with tempfile.TemporaryDirectory(prefix="km-cross-", dir=out) as build:
        cwd = Path(build)
        build_launcher(cwd, payload, version, args)
        complete_imports(payload, args.wheel_tree / "PySide6", packages / "PySide6")
        write_notices(payload, version, pins["pyside6"])
        portable = out / f"KeeneticManager-{version}-portable.zip"
        setup = out / f"KeeneticManager-{version}-Setup.exe"
        build_portable(payload, portable)
        print("Portable verified:", portable, flush=True)
        build_installer(cwd, payload, setup, version, args.makensis)
        with (out / "SHA256SUMS.txt").open("w", encoding="ascii", newline="\n") as sums:
            for artifact in (portable, setup):
                with artifact.open("rb") as f:
                    sums.write(f'{hashlib.file_digest(f, "sha256").hexdigest()}  {artifact.name}\n')


if __name__ == "__main__":
    main()
