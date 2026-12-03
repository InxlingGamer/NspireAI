"""Build an in-place Windows laptop install zip. Never starts Java or USB.

Runtime closure is obtained by walking real Python Import/ImportFrom nodes,
including imports inside functions and optional-backend branches. No entrypoint
is executed. External modules/data are installed by requirements.txt.
"""
from __future__ import annotations

import ast
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from bridge.winhost import locate_ti_home


def runtime_files():
    seeds = ['scripts/win/run_bridge.py', 'scripts/pagectl.py',
             'scripts/chatgpt.py', 'scripts/contextpacks.py',
             'scripts/probe-nspire-usb.py', 'bridge/bridge.py']
    pending = [ROOT / item for item in seeds]
    found = set()
    while pending:
        path = pending.pop()
        if path in found:
            continue
        found.add(path)
        tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
        package = list(path.relative_to(ROOT).parts[:-1])
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [item.name.split('.') for item in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = package[:len(package) - node.level + 1] if node.level else []
                base = base + (node.module.split('.') if node.module else [])
                names = [base] + [base + item.name.split('.') for item in node.names]
            for name in names:
                candidate = ROOT.joinpath(*name).with_suffix('.py')
                init = ROOT.joinpath(*name, '__init__.py')
                for local in (candidate, init):
                    if local.is_file() and not local.name.startswith('test_'):
                        pending.append(local)
    return sorted(found)


def ti_version(ti):
    import winreg
    key = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, i)) as item:
                        location = winreg.QueryValueEx(item, 'InstallLocation')[0]
                        name = winreg.QueryValueEx(item, 'DisplayName')[0]
                        if location and (Path(location).resolve() == ti or (Path(location) / name).resolve() == ti):
                            return winreg.QueryValueEx(item, 'DisplayVersion')[0]
                except OSError:
                    pass
    return 'unknown'


def read_version():
    """The package version: the single line of VERSION at the repo root (MAJOR.MINOR)."""
    text = (ROOT / 'VERSION').read_text(encoding='ascii').strip()
    if not re.fullmatch(r'[0-9]+\.[0-9]+', text):
        raise RuntimeError(f'VERSION must be MAJOR.MINOR (e.g. 1.2), not {text!r}')
    return text


def main():
    number = read_version()
    output = ROOT / f'dist/NspireAI-laptop-{number}.zip'
    if output.exists():
        raise RuntimeError(f'{output.name} already exists. Bump VERSION for a new package.')
    status = subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=normal'], cwd=ROOT, text=True)
    if status:
        raise RuntimeError('The working tree is not clean; commit first so the package matches a commit:\n' + status)
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    tag = f'v{number}'
    tagged = subprocess.run(['git', 'rev-parse', '-q', '--verify', f'refs/tags/{tag}^{{commit}}'],
                            cwd=ROOT, text=True, capture_output=True).stdout.strip()
    if tagged and tagged != sha:
        raise RuntimeError(f'Tag {tag} is on {tagged[:8]}, not HEAD {sha[:8]}. Bump VERSION.')
    ti = locate_ti_home()
    helper = ROOT / 'bridge/nspire-navnet-helper'
    sources = sorted(helper.glob('*.java'))
    classes = sorted((helper / 'build').glob('*.class'))
    usable = all((helper / 'build' / name).is_file() for name in
                 ('NspireNavnetHelper.class', 'NspireRemoteControl.class'))
    stale = not usable or min((p.stat().st_mtime for p in classes), default=0) < max(p.stat().st_mtime for p in sources)
    if stale:
        javac = os.environ.get('NSPIRE_JAVAC')
        if not javac:
            base = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Eclipse Adoptium'
            javac = next((str(p) for p in sorted(base.glob('jdk-*/bin/javac.exe'), reverse=True)), None)
        if not javac:
            raise RuntimeError('Helper classes are stale/missing and no javac was found. Set NSPIRE_JAVAC.')
        (helper / 'build').mkdir(exist_ok=True)
        subprocess.run([javac, '--release', '22', '-cp', str(ti / 'lib/*'),
                        '-d', str(helper / 'build'), *map(str, sources)], check=True)
        classes = sorted((helper / 'build').glob('*.class'))
        print('Compiled helper classes with --release 22 (no Java runtime started).')
    else:
        print('Prebuilt helper classes are current.')
    page = ROOT / 'src/page/nspire_ai.tns'
    subprocess.run([sys.executable, str(ROOT / 'scripts/check-zehn.py'), str(page)], check=True)
    digest = hashlib.sha256(page.read_bytes()).hexdigest()
    print('Page SHA256:', digest)
    subprocess.run(['git', 'check-ignore', 'dist/probe'], cwd=ROOT, check=True, capture_output=True)
    dirty = False  # a dirty tree is refused above
    now = datetime.now().astimezone()
    # Reading release is deliberately used instead of invoking TI java.exe.
    release = dict(line.split('=', 1) for line in (ti / 'jre/release').read_text().splitlines() if '=' in line)
    version = dict(version=number, git_sha=sha, dirty=dirty, build_date=now.isoformat(), page_sha256=digest,
                   ti_display_version=ti_version(ti), ti_java_version=release['JAVA_VERSION'].strip('"'),
                   ti_java_version_source='jre/release (java.exe not executed)')
    target = ROOT / 'dist/NspireAI-laptop'
    # Fixed target, resolved and checked before recursive deletion.
    if (not target.resolve().is_relative_to(ROOT.resolve()) or
            target.resolve().parent != (ROOT / 'dist').resolve() or target.is_symlink()):
        raise RuntimeError('Unsafe dist target')
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    def copy(source, destination):
        output = target / destination
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, output)
    included = runtime_files()
    for path in included:
        copy(path, Path('app') / path.relative_to(ROOT))
    # Data-read audit: commands loads this JSON; renderer fonts come from Windows
    # or matplotlib; the English word list is bridge/data. Home data is
    # created at runtime.
    for name in ('requirements.txt', 'commands.default.json', 'data/en_words.txt.gz'):
        copy(ROOT / 'bridge' / name, Path('app/bridge') / name)
    copy(ROOT / 'scripts/win/run-bridge.cmd', 'app/scripts/win/run-bridge.cmd')
    for path in sources + classes:
        copy(path, Path('app/bridge/nspire-navnet-helper') / path.relative_to(helper))
    packaging = ROOT / 'packaging/laptop'
    readme = packaging / 'README-FIRST.txt'
    if not readme.exists():
        readme.write_text('Extract the zip to a permanent folder.\nDouble-click Setup.cmd.\nCalculator files are in calculator/.\n', encoding='ascii')
    for path in packaging.iterdir():
        if path.is_file():
            destination = path.name if path.name in ('Setup.cmd', 'README-FIRST.txt') else Path('app/packaging') / path.name
            copy(path, destination)
    copy(ROOT / 'LICENSE', 'LICENSE')
    copy(page, 'calculator/nspire_ai.tns')
    (target / 'calculator/nspire_ai.tns.sha256').write_text(digest + '  nspire_ai.tns\n', encoding='ascii')
    for path in sorted((ROOT / 'third_party/ndless-r2022').iterdir()):
        if path.suffix == '.tns' or path.name == 'README.md':
            copy(path, Path('calculator/ndless') / path.name)
    (target / 'VERSION.txt').write_text(json.dumps(version, indent=2) + '\n', encoding='ascii')
    manifest = [str(p.relative_to(ROOT)).replace('\\', '/') for p in included]
    (target / 'app/packaging/runtime-files.txt').write_text('\n'.join(manifest) + '\n', encoding='ascii')
    # A single timestamp (ZIP's two-second precision) guarantees classes >= Java.
    timestamp = now.timetuple()[:6]
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(target.rglob('*')):
            if path.is_file():
                entry = zipfile.ZipInfo('NspireAI-laptop/' + path.relative_to(target).as_posix(), timestamp)
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, path.read_bytes())
    print('Runtime Python closure (AST imports, including deferred imports):')
    print('\n'.join(manifest))
    print('VERSION:', json.dumps(version))
    if not tagged:
        subprocess.run(['git', 'tag', tag, sha], cwd=ROOT, check=True)
        print(f'Tagged {sha[:8]} as {tag} (local only, not pushed).')
    print('ZIP:', output)
    print('Package tree:')
    for path in sorted(target.rglob('*')):
        if path.is_file():
            print('  ' + path.relative_to(target).as_posix())


if __name__ == '__main__':
    main()
