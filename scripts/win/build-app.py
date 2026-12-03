"""Build the NspireAI desktop app (PyInstaller, one folder) and its zip.

  app-build\\.venv\\Scripts\\python.exe scripts\\win\\build-app.py          release: clean tree,
                                                         dist\\NspireAI-<VERSION>.zip, tag v<VERSION>
  app-build\\.venv\\Scripts\\python.exe scripts\\win\\build-app.py --dev    any tree, dist\\app-dev\\NspireAI
                                                         (no zip, no tag)

Output folder:
  NspireAI\\NspireAI.exe            the window (no console)
  NspireAI\\nspireai-bridge.exe     console runner: the bridge, the USB probe and the
                                   sign-in run in it, hidden (it has no window)
  NspireAI\\_internal\\             Python, Qt, the bridge's packages and data files
The bridge's own code is frozen unchanged; its data files sit where the code
looks for them (next to the module, as in the repository). Never starts Java or USB.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "app-build"
SCRIPTS = ["scripts/win/run_bridge.py", "scripts/probe-nspire-usb.py", "scripts/chatgpt.py",
           "scripts/pagectl.py", "scripts/contextpacks.py"]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def script_imports():
    """Top-level module names the bundled scripts import (they run from source, so
    PyInstaller would not see them)."""
    names = set()
    for script in SCRIPTS:
        tree = ast.parse((ROOT / script).read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names.add(node.module)
    return sorted(n for n in names if not n.startswith(("bridge", "desktop")))


def version_resource(version: str, sha: str) -> str:
    major, minor = (int(x) for x in version.split("."))
    return f"""
VSVersionInfo(
  ffi=FixedFileInfo(filevers=({major}, {minor}, 0, 0), prodvers=({major}, {minor}, 0, 0),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'NspireAI'),
      StringStruct('FileDescription', 'NspireAI'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'NspireAI'),
      StringStruct('LegalCopyright', 'GPL-3.0'),
      StringStruct('OriginalFilename', 'NspireAI.exe'),
      StringStruct('ProductName', 'NspireAI'),
      StringStruct('ProductVersion', '{version} ({sha[:8]})')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", action="store_true", help="build from the working tree, no zip or tag")
    args = parser.parse_args()

    version = (ROOT / "VERSION").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+", version):
        raise SystemExit(f"VERSION must be MAJOR.MINOR, not {version!r}")
    sha = git("rev-parse", "HEAD")
    dirty = bool(git("status", "--porcelain", "--untracked-files=normal"))
    zip_path = ROOT / "dist" / f"NspireAI-{version}.zip"
    if not args.dev:
        if dirty:
            raise SystemExit("The working tree is not clean; commit first (or use --dev).")
        if zip_path.exists():
            raise SystemExit(f"{zip_path.name} already exists. Bump VERSION for a new package.")
        tagged = subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/v{version}^{{commit}}"],
                                cwd=ROOT, text=True, capture_output=True).stdout.strip()
        if tagged and tagged != sha:
            raise SystemExit(f"Tag v{version} is on {tagged[:8]}, not HEAD. Bump VERSION.")

    helper = ROOT / "bridge" / "nspire-navnet-helper"
    classes = sorted((helper / "build").glob("*.class"))
    sources = sorted(helper.glob("*.java"))
    if not classes or min(p.stat().st_mtime for p in classes) < max(p.stat().st_mtime for p in sources):
        raise SystemExit("Java helper classes are missing or older than the sources; "
                         "compile the helper sources with javac --release 22 first (see docs/windows-build.md).")
    page = ROOT / "src" / "page" / "nspire_ai.tns"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "check-zehn.py"), str(page)], check=True)
    page_sha = hashlib.sha256(page.read_bytes()).hexdigest()

    icon = ROOT / "packaging" / "app" / "icon"
    if not (icon / "NspireAI.ico").exists():
        subprocess.run([sys.executable, str(icon / "make-icon.py")], check=True)

    WORK.mkdir(exist_ok=True)
    stage = WORK / "stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    now = datetime.now().astimezone()
    info = dict(version=version, git_sha=sha, dirty=dirty, build_date=now.isoformat(timespec="seconds"),
                page_sha256=page_sha)
    (stage / "build-info.json").write_text(json.dumps(info, indent=2) + "\n", encoding="ascii")
    (stage / "version.txt").write_text(version_resource(version, sha), encoding="utf-8")

    datas = [
        (ROOT / "VERSION", "."),
        (stage / "build-info.json", "."),
        (ROOT / "LICENSE", "."),
        (ROOT / "bridge" / "commands.default.json", "bridge"),
        (ROOT / "bridge" / "data" / "en_words.txt.gz", "bridge/data"),
        (icon / "NspireAI.ico", "packaging/app/icon"),
        (icon / "icon-1024.png", "packaging/app/icon"),
    ]
    datas += [(path, "bridge/nspire-navnet-helper/build") for path in classes]
    datas += [(ROOT / script, str(Path(script).parent).replace("\\", "/")) for script in SCRIPTS]
    datas += [(path, "desktop/qml") for path in sorted((ROOT / "desktop" / "qml").iterdir()) if path.is_file()]

    bridge_modules = sorted("bridge." + p.stem for p in (ROOT / "bridge").glob("*.py")
                            if not p.name.startswith("test_") and p.stem != "__init__")
    hidden = ["bridge"] + bridge_modules + ["desktop.core", "desktop.runner", "desktop.ui", "desktop.winapi",
                                            "desktop.shots"] + script_imports()
    spec = f"""
# Generated by scripts/win/build-app.py
from PyInstaller.utils.hooks import collect_submodules
hidden = {hidden!r}
try:  # web search engines are imported by name at run time
    hidden += collect_submodules('ddgs')
except Exception:
    pass
a = Analysis([{str(ROOT / 'desktop' / 'main.py')!r}], pathex=[{str(ROOT)!r}],
             datas={[(str(s), d) for s, d in datas]!r},
             hiddenimports=hidden,
             excludes=['tkinter', '_tkinter', 'matplotlib.backends.backend_tkagg', 'IPython', 'pytest',
                       'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.Qt3DCore',
                       'PySide6.QtMultimedia', 'PySide6.QtCharts', 'PySide6.QtDataVisualization',
                       'PySide6.QtTest'],  # PySide6.QtQuick needs PySide6.QtOpenGL
             noarchive=False)
pyz = PYZ(a.pure)
window = EXE(pyz, a.scripts, [], exclude_binaries=True, name='NspireAI', console=False,
             icon={str(icon / 'NspireAI.ico')!r}, version={str(stage / 'version.txt')!r}, upx=False)
runner = EXE(pyz, a.scripts, [], exclude_binaries=True, name='nspireai-bridge', console=True,
             icon={str(icon / 'NspireAI.ico')!r}, version={str(stage / 'version.txt')!r}, upx=False)
COLLECT(window, runner, a.binaries, a.datas, name='NspireAI', upx=False)
"""
    spec_path = stage / "NspireAI.spec"
    spec_path.write_text(spec, encoding="utf-8")
    dist = (ROOT / "dist" / "app-dev") if args.dev else (WORK / "dist")
    shutil.rmtree(dist / "NspireAI", ignore_errors=True)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
                    "--distpath", str(dist), "--workpath", str(WORK / "work"), str(spec_path)], check=True, cwd=stage)
    folder = dist / "NspireAI"
    # Not needed: Qt's software OpenGL fallback (Qt Quick uses Direct3D 11) and Qt's translations.
    for extra in ("_internal/PySide6/opengl32sw.dll", "_internal/PySide6/translations", "_internal/PySide6/qml/QtTest"):
        target = folder / extra
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    print("Built", folder)
    if args.dev:
        return

    # The release zip: the app folder + calculator files + README.
    readme = ROOT / "packaging" / "app" / "README-FIRST.txt"
    top = f"NspireAI-{version}/"  # extract to C:\\NspireAI -> C:\\NspireAI\\NspireAI-<version>
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, top + path.relative_to(folder).as_posix())
        archive.write(readme, top + "README-FIRST.txt")
        archive.write(page, top + "calculator/nspire_ai.tns")
        archive.writestr(top + "calculator/nspire_ai.tns.sha256", page_sha + "  nspire_ai.tns\n")
        for path in sorted((ROOT / "third_party" / "ndless-r2022").iterdir()):
            if path.suffix == ".tns" or path.name == "README.md":
                archive.write(path, top + "calculator/ndless/" + path.name)
        archive.writestr(top + "VERSION.txt", json.dumps(info, indent=2) + "\n")
    if not subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/v{version}"], cwd=ROOT,
                          capture_output=True).stdout.strip():
        subprocess.run(["git", "tag", f"v{version}", sha], cwd=ROOT, check=True)
        print(f"Tagged {sha[:8]} as v{version} (local only, not pushed).")
    print("ZIP:", zip_path, f"{zip_path.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
