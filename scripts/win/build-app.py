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
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "app-build"
BUILD_LOCK_NAME = "build.lock"
SCRIPTS = ["scripts/win/run_bridge.py", "scripts/probe-nspire-usb.py", "scripts/chatgpt.py",
           "scripts/pagectl.py", "scripts/contextpacks.py"]
HELPER_CLASSES = ("NspireNavnetHelper.class", "NspireNavnetHelper$1.class",
                  "NspireNavnetHelper$2.class", "NspireRemoteControl.class",
                  "NspireRemoteControl$Check.class", "CalculatorInstall.class", "CalculatorInstall$FileAction.class")
HELPER_SOURCES = ("NspireNavnetHelper.java", "NspireRemoteControl.java", "CalculatorInstall.java")
QML_FILES = ("ContextPage.qml", "Glyph.qml", "HomePage.qml", "InfoBar.qml", "LogPage.qml",
             "Main.qml", "NavItem.qml", "PageHeader.qml", "qmldir", "SectionLabel.qml",
             "SettingsCard.qml", "SettingsPage.qml", "SetupChecklist.qml", "StateText.qml", "Theme.qml")
PUBLIC_REPO = "https://github.com/InxlingGamer/NspireAI"
PUBLIC_TAG_TIMEOUT_SECONDS = 30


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


VERSION_FORMAT = re.compile(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?")


def version_resource(version: str, sha: str) -> str:
    major, minor, patch = (*(int(x) for x in version.split(".")), 0)[:3]
    return f"""
VSVersionInfo(
  ffi=FixedFileInfo(filevers=({major}, {minor}, {patch}, 0), prodvers=({major}, {minor}, {patch}, 0),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'NspireAI'),
      StringStruct('FileDescription', 'NspireAI'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'NspireAI'),
      StringStruct('LegalCopyright', 'Copyright (C) 2026 InxlingGamer and NspireAI contributors. GPL-3.0.'),
      StringStruct('OriginalFilename', 'NspireAI.exe'),
      StringStruct('ProductName', 'NspireAI'),
      StringStruct('ProductVersion', '{version} ({sha[:8]})')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def bundled_packages(analysis_toc: Path) -> list[str]:
    """Match collected source/binary/data files to installed wheel RECORDs.

    Use Analysis output, not everything installed in the build environment.
    PyInstaller's own embedded runtime has a separate notice below.
    """
    collected = set()

    def visit(value):
        if isinstance(value, (list, tuple)):
            if (len(value) == 3 and isinstance(value[1], str)
                    and value[2] in {"PYMODULE", "PYSOURCE", "EXTENSION", "BINARY", "DATA"}):
                collected.add(str(Path(value[1]).resolve()).casefold())
            for child in value:
                visit(child)

    visit(ast.literal_eval(analysis_toc.read_text(encoding="utf-8")))
    excluded = {"pip", "setuptools", "pip-licenses", "prettytable", "pyinstaller",
                "pyinstaller-hooks-contrib", "altgraph", "pefile", "pywin32-ctypes"}
    packages = []
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if re.sub(r"[-_.]+", "-", name).lower() in excluded:
            continue
        if any(str(Path(dist.locate_file(f)).resolve()).casefold() in collected for f in dist.files or ()):
            packages.append(name)
    if not packages:
        raise RuntimeError("No bundled packages found in PyInstaller Analysis output")
    return sorted(packages, key=str.casefold)


def public_tag_commit(version: str) -> str:
    tag = f"refs/tags/v{version}"
    try:
        # Isolate repository config, URL rewrites and home-based credentials (including netrc).
        with tempfile.TemporaryDirectory(prefix="nspireai-public-tag-") as directory:
            env = {name: value for name, value in os.environ.items()
                   if not name.upper().startswith("GIT_") and name.upper() != "NETRC"}
            env.update(HOME=directory, USERPROFILE=directory, CURL_HOME=directory,
                       GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_CEILING_DIRECTORIES=str(Path(directory).parent),
                       GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="")
            output = subprocess.check_output(
                ["git", "-c", "credential.helper=", "-c", "http.followRedirects=false",
                 "ls-remote", PUBLIC_REPO + ".git", tag, tag + "^{}"],
                cwd=directory, env=env, text=True, timeout=PUBLIC_TAG_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return ""
    refs = dict((ref, sha) for sha, ref in (line.split() for line in output.splitlines()))
    return refs.get(tag + "^{}") or refs.get(tag, "")


def verify_public_tag(version: str, sha: str, *, allow_unpublished_tag: bool = False) -> str:
    release_url = f"{PUBLIC_REPO}/tree/v{version}"
    remote = public_tag_commit(version)
    if remote != sha:
        status = f"points to {remote}" if remote else "could not be verified"
        message = (f"Public tag v{version} {status}; it must point to build commit {sha} "
                   "before publishing. Use --allow-unpublished-tag for a local build.")
        if not allow_unpublished_tag:
            raise SystemExit(message)
        print(f"WARNING: {message}", file=sys.stderr)
    return release_url


def component_sources(version: str, sha: str, release_url: str = "") -> str:
    """Resolve exact source downloads using this build interpreter's versions."""
    from PySide6.QtCore import qVersion
    versions = {name: metadata.version(dist) for name, dist in (
        ("PyMuPDF", "PyMuPDF"), ("PyInstaller", "PyInstaller"),
        ("PySide6", "PySide6-Essentials"), ("shiboken6", "shiboken6"))}
    versions["Qt"] = qVersion()
    if not release_url:
        release_url = verify_public_tag(version, sha, allow_unpublished_tag=True)
    downloads = json.loads(subprocess.check_output(
        ["node", str(ROOT / "scripts/win/source-downloads.mjs"), json.dumps(versions)],
        text=True, encoding="utf-8"))
    lines = ["Source code for third-party components", "=" * 38,
             "Download the corresponding source for the bundled versions from:"]
    for item in downloads:
        lines += [f"{item['component']} {item['version']}: {item['url']}"]
        if "sha256" in item:
            lines += [f"  SHA256: {item['sha256']}"]
        lines += [f"  Verified from: {item['evidence']}"]
    lines += ["Ndless r2022: https://github.com/ndless-nspire/Ndless/tree/r2022",
              "  Tag commit: b88e4af2f74f10f3b28c9f7290a79de8fd9108b8",
              "  Verified with git ls-remote --tags https://github.com/ndless-nspire/Ndless.git r2022",
              "The fork's own complete source is the GitHub repository at the release tag:",
              f"  {release_url}",
              'GPLv3 section 13 permits combining GPL-3.0 code with AGPL-3.0 PyMuPDF:',
              '  "permission to link or combine any covered work with a work licensed"',
              '  (LICENSE section 13; the following line specifies GNU AGPL version 3.)',
              'The AGPL special requirements apply to the combination as section 13 states.']
    return "\n".join(lines) + "\n"


def wordfreq_notice() -> str:
    """The wheel's short Apache notice omits the README's data attribution."""
    description = metadata.distribution("wordfreq").metadata.get("Description", "")
    if "## License" not in description or "## Citing wordfreq" not in description:
        raise RuntimeError("wordfreq metadata lacks its README License section; review the installed version")
    section = description.split("## License", 1)[1].split("## Citing wordfreq", 1)[0]
    # Some upstream README revisions insert a conversion FAQ after License.
    section = section.split("## Can I convert", 1)[0]
    return f"wordfreq {metadata.version('wordfreq')} - README License section (installed wheel)\n" + section.strip()


def generate_third_party_licenses(destination: Path, analysis_toc: Path,
                                  version: str, sha: str, release_url: str = "") -> list[str]:
    """Generate release notices with this interpreter; never starts the app or TI tools."""
    packages = bundled_packages(analysis_toc)
    report = subprocess.check_output(
        [sys.executable, "-m", "piplicenses", "--with-license-file", "--no-license-path",
         "--with-urls", "--format=plain-vertical", "--packages", *packages],
        text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    sections = [
        "NspireAI - third-party licenses\n"
        "Generated from the build interpreter's installed metadata and PyInstaller Analysis.\n"
        "NspireAI itself is GPL-3.0; see LICENSE and NOTICE.md.\n"
        + component_sources(version, sha, release_url) + "\n"
        "Bundled Python distributions: " + ", ".join(packages) + "\n\n" + report,
    ]

    def append_file(title, path):
        sections.append(title + "\n" + "=" * len(title) + "\n" + path.read_text(encoding="utf-8"))

    # pip-licenses' legacy --with-license-file can say UNKNOWN for modern
    # dist-info/licenses directories. Preserve every wheel license/notice,
    # including licenses for native libraries, instead of trusting that field.
    sections.append("Wheel license and attribution files\n"
                    "UNKNOWN file fields above are pip-licenses discovery results; "
                    "the recorded wheel files follow in full.")
    for name in packages:
        dist = metadata.distribution(name)
        for entry in sorted(dist.files or (), key=str):
            relative = str(entry).replace("\\", "/")
            if ".dist-info/" in relative and (
                    "/licenses/" in relative.lower()
                    or re.search(r"(?:license|copying|notice|authors)", entry.name, re.I)):
                append_file(f"{name} {dist.version} - {relative}", Path(dist.locate_file(entry)))

    append_file("CPython " + sys.version.split()[0] + " - interpreter license and bundled notices",
                Path(sys.base_prefix) / "LICENSE.txt")
    installer = metadata.distribution("PyInstaller")
    copying = next(f for f in installer.files if f.name == "COPYING.txt")
    append_file("PyInstaller " + installer.version + " - bootloader exception and runtime licensing",
                Path(installer.locate_file(copying)))
    from PySide6.QtCore import qVersion
    qt_version = qVersion()
    sections.append(
        f"Qt {qt_version} / PySide6 {metadata.version('PySide6-Essentials')}\n"
        "Qt is used under LGPL-3.0. Its DLLs are separate replaceable files in _internal\\PySide6.\n"
        "PySide6/Shiboken license alternatives are recorded in their package metadata above.\n")
    append_file("Qt / PySide6 - GNU Lesser General Public License version 3",
                ROOT / "packaging/app/licenses/LGPL-3.0.txt")
    append_file("PyMuPDF - GNU Affero General Public License version 3",
                ROOT / "packaging/app/licenses/AGPL-3.0.txt")
    # Font files have their own notices, independent of matplotlib's main license.
    mpl = metadata.distribution("matplotlib")
    for name in ("LICENSE_DEJAVU", "LICENSE_STIX"):
        append_file("matplotlib bundled fonts - " + name,
                    Path(mpl.locate_file("matplotlib/mpl-data/fonts/ttf/" + name)))
    append_file("Ndless r2022 - MPL 1.1 (upstream license, HTML text)",
                ROOT / "third_party/ndless-r2022/LICENSE-MPL-1.1.html")
    sections.append(wordfreq_notice())
    destination.write_text("\n\n".join(sections) + "\n", encoding="utf-8", newline="\n")
    return packages


def check_lock_versions(lock_path: Path = ROOT / "scripts/win/requirements-lock.txt",
                        *, dev: bool = False) -> None:
    """Require the release interpreter's installed versions to match the lock."""
    mismatches = []
    for name, expected in re.findall(r"^([A-Za-z0-9_.-]+)==([^\s\\]+)",
                                     lock_path.read_text(encoding="utf-8"), re.M):
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            installed = "not installed"
        if installed != expected:
            mismatches.append(f"{name} is {installed}; release lock requires {expected}")
    if mismatches and not dev:
        raise SystemExit("Build dependency mismatch:\n" + "\n".join(mismatches))
    for mismatch in mismatches:
        print(f"WARNING: {mismatch}", file=sys.stderr)


def bundle_files(directory: Path, names: tuple[str, ...]) -> list[Path]:
    paths = [directory / name for name in names]
    missing = [path.name for path in paths if not path.is_file()]
    if missing:
        raise SystemExit(f"Missing build inputs in {directory}: {', '.join(missing)}")
    return paths


def release_preflight(version, sha, dirty, zip_path):
    if dirty:
        raise SystemExit("The working tree is not clean; commit first (or use --dev).")
    if zip_path.exists():
        raise SystemExit(f"{zip_path.name} already exists. Bump VERSION for a new package.")
    tagged = subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/v{version}^{{commit}}"],
                            cwd=ROOT, text=True, capture_output=True).stdout.strip()
    if tagged and tagged != sha:
        raise SystemExit(f"Tag v{version} is on {tagged[:8]}, not HEAD. Bump VERSION.")


def stage_release_page(page: Path, stage: Path) -> Path:
    staged_page = stage / page.name
    try:
        shutil.copyfile(page, staged_page)
        shutil.copyfile(page.with_suffix(".tns.stamp"), staged_page.with_suffix(".tns.stamp"))
    except OSError as exc:
        raise SystemExit(f"Could not stage the calculator page or stamp: {exc}") from None
    if subprocess.run([sys.executable, str(ROOT / "scripts/win/page-stamp.py"), "verify",
                       str(staged_page)]).returncode:
        raise SystemExit("Page provenance check failed. Run scripts\\win\\build-calc.cmd page.")
    return staged_page


def release_helper_classes(helper: Path, build: Path) -> list[Path]:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from bridge.winhost import compile_helper, locate_javac, locate_ti_home

    sources = bundle_files(helper, HELPER_SOURCES)
    javac = locate_javac()
    compiler_error = "Release build needs javac from a JDK (22 or newer). Set NSPIRE_JAVAC or JAVA_HOME."
    try:
        ti = locate_ti_home()
    except RuntimeError as exc:
        raise SystemExit(str(exc) if javac else f"{compiler_error}\n{exc}") from None
    if not javac:
        bundled_compiler = ti / "jre/bin/javac.exe"
        if not bundled_compiler.is_file():
            raise SystemExit(compiler_error)
        javac = str(bundled_compiler)
    compile_helper(javac, ti, build, sources)
    return bundle_files(build, HELPER_CLASSES)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", action="store_true", help="build from the working tree, no zip or tag")
    parser.add_argument("--allow-unpublished-tag", action="store_true",
                        help="allow a local release ZIP before the matching public tag exists")
    args = parser.parse_args()
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from bridge.hostlock import InstanceLock

    try:
        lock = InstanceLock(WORK / BUILD_LOCK_NAME)
    except BlockingIOError:
        raise SystemExit("Another NspireAI app build is already running.") from None
    with lock:
        build_app(args)


def build_app(args):
    check_lock_versions(dev=args.dev)

    version = (ROOT / "VERSION").read_text(encoding="ascii").strip()
    if not VERSION_FORMAT.fullmatch(version):
        raise SystemExit(f"VERSION must be MAJOR.MINOR or MAJOR.MINOR.PATCH, not {version!r}")
    sha = git("rev-parse", "HEAD")
    dirty = bool(git("status", "--porcelain", "--untracked-files=normal"))
    zip_path = ROOT / "dist" / f"NspireAI-{version}.zip"
    release_url = ""
    if not args.dev:
        release_preflight(version, sha, dirty, zip_path)

    helper = ROOT / "bridge" / "nspire-navnet-helper"
    if args.dev:
        classes = bundle_files(helper / "build", HELPER_CLASSES)
        sources = bundle_files(helper, HELPER_SOURCES)
        if min(p.stat().st_mtime for p in classes) < max(p.stat().st_mtime for p in sources):
            raise SystemExit("Java helper classes are missing or older than the sources; "
                             "compile the helper sources with javac --release 22 first (see docs/BUILDING.md).")
    page = ROOT / "src" / "page" / "nspire_ai.tns"
    stage = WORK / "stage"
    if not args.dev:
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir()
        page = stage_release_page(page, stage)
        release_url = verify_public_tag(version, sha, allow_unpublished_tag=args.allow_unpublished_tag)
    subprocess.run([sys.executable, str(ROOT / "scripts" / "check-zehn.py"), str(page)], check=True)
    page_sha = hashlib.sha256(page.read_bytes()).hexdigest()

    icon = ROOT / "packaging" / "app" / "icon"
    if not (icon / "NspireAI.ico").exists():
        subprocess.run([sys.executable, str(icon / "make-icon.py")], check=True)

    if args.dev:
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir()
    else:
        classes = release_helper_classes(helper, stage / "helper")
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
        (icon / "NspireAI.ico", "packaging/app/icon"),
        (icon / "icon-1024.png", "packaging/app/icon"),
    ]
    datas += [(path, "bridge/nspire-navnet-helper/build") for path in classes]
    datas += [(ROOT / script, str(Path(script).parent).replace("\\", "/")) for script in SCRIPTS]
    datas += [(path, "desktop/qml") for path in bundle_files(ROOT / "desktop" / "qml", QML_FILES)]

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
             hiddenimports=hidden, hookspath=[{str(ROOT / "scripts/win/hooks")!r}],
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
    for name in ("LICENSE", "NOTICE.md"):
        shutil.copyfile(ROOT / name, folder / name)
    shutil.copyfile(ROOT / "docs/PRIVACY.md", folder / "PRIVACY.md")
    generate_third_party_licenses(folder / "THIRD-PARTY-LICENSES.txt",
                                  WORK / "work/NspireAI/Analysis-00.toc", version, sha, release_url)
    # Not needed: Qt's software OpenGL fallback (Qt Quick uses Direct3D 11) and Qt's translations.
    for extra in ("_internal/PySide6/opengl32sw.dll", "_internal/PySide6/translations", "_internal/PySide6/qml/QtTest"):
        target = folder / extra
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    calculator = folder / "calculator"
    ndless = calculator / "ndless"
    ndless.mkdir(parents=True)
    shutil.copyfile(page, calculator / "nspire_ai.tns")
    (calculator / "nspire_ai.tns.sha256").write_text(page_sha + "  nspire_ai.tns\n", encoding="ascii", newline="\n")
    for path in sorted((ROOT / "third_party" / "ndless-r2022").iterdir()):
        if path.suffix == ".tns" or path.name in ("README.md", "LICENSE-MPL-1.1.html"):
            shutil.copyfile(path, ndless / path.name)
    print("Built", folder)
    if args.dev:
        return

    write_release_zip(zip_path, folder, ROOT / "packaging/app/README-FIRST.txt", version, info)
    if not subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/v{version}"], cwd=ROOT,
                          capture_output=True).stdout.strip():
        subprocess.run(["git", "tag", f"v{version}", sha], cwd=ROOT, check=True)
        print(f"Tagged {sha[:8]} as v{version} (local only, not pushed).")
    print("ZIP:", zip_path, f"{zip_path.stat().st_size / 1e6:.0f} MB")


def write_release_zip(zip_path, folder, readme, version, info):
    top = f"NspireAI-{version}/"
    zip_path.parent.mkdir(exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(dir=zip_path.parent, prefix=zip_path.name + ".",
                                            suffix=".tmp", delete=False)
    temp_path = Path(temporary.name)
    try:
        with temporary, zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED,
                                        compresslevel=9) as archive:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    archive.write(path, top + path.relative_to(folder).as_posix())
            archive.write(readme, top + "README-FIRST.txt")
            archive.writestr(top + "VERSION.txt", json.dumps(info, indent=2) + "\n")
        os.replace(temp_path, zip_path)
    finally:
        temp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
