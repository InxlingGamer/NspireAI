"""Native Windows TI runtime discovery and owned RemoteNavnetServer cleanup.

No USB calls occur during discovery, compilation or process enumeration.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

SERVER = "com.ti.eps.navnet.server.RemoteNavnetServer"
STUDENT = "TI-Nspire CX CAS Student Software.exe"


def registry_installs():
    import winreg
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, i)) as item:
                            name = winreg.QueryValueEx(item, "DisplayName")[0]
                            if "TI-Nspire" in name and "Student Software" in name:
                                yield Path(winreg.QueryValueEx(item, "InstallLocation")[0])
                    except OSError:
                        continue
        except OSError:
            continue


def locate_ti_home() -> Path:
    override = os.environ.get("NSPIRE_TI_HOME")
    default = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "TI Education" / "TI-Nspire CX CAS Student Software"
    candidates = [Path(override)] if override else [default]
    def valid(path):
        return (path / "lib" / "navnet.jar").is_file() and (path / "lib" / "navnet.dll").is_file() and (path / "lib" / "connectors").is_dir()
    for path in candidates:
        if valid(path):
            return path.resolve()
    if not override:
        for path in registry_installs():
            if valid(path):
                return path.resolve()
    raise RuntimeError("TI Student Software runtime not found; set NSPIRE_TI_HOME to its installation directory (lib/navnet.jar, navnet.dll and connectors required)")


def locate_javac():
    for key in ("NSPIRE_JAVAC", "JAVA_HOME"):
        if os.environ.get(key):
            path = Path(os.environ[key])
            if key == "JAVA_HOME":
                path = path / "bin" / "javac.exe"
            if path.is_file():
                return str(path)
    found = shutil.which("javac.exe")
    if found:
        return found
    base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Eclipse Adoptium"
    return next((str(p) for p in sorted(base.glob("jdk-*/bin/javac.exe"), reverse=True)), None)


def helper_command(repo: Path = None):
    repo = repo or Path(__file__).resolve().parents[1]
    ti = locate_ti_home()
    java = Path(os.environ.get("NSPIRE_HOST_JAVA", str(ti / "jre" / "bin" / "java.exe")))
    if not java.is_file():
        raise RuntimeError(f"TI Java runtime missing: {java}")
    source = repo / "bridge" / "nspire-navnet-helper"
    build = Path(os.environ.get("NSPIRE_NAVNET_JAVA_HELPER", str(source / "build"))).resolve()
    sources = sorted(source.glob("*.java"))
    classes = list(build.glob("*.class"))
    usable = (build / "NspireNavnetHelper.class").is_file() and (build / "NspireRemoteControl.class").is_file()
    stale = not usable or (sources and min((p.stat().st_mtime for p in classes), default=0) < max(p.stat().st_mtime for p in sources))
    if stale:
        javac = locate_javac()
        if javac and sources:
            build.mkdir(parents=True, exist_ok=True)
            subprocess.run([javac, "--release", "22", "-cp", str(ti / "lib" / "*"), "-d", str(build), *map(str, sources)], check=True)
        elif not usable:
            raise RuntimeError("No prebuilt Java helper classes and no javac found; set NSPIRE_JAVAC or JAVA_HOME to a JDK (22 or newer)")
    return [str(java.resolve()), "-cp", str(build) + ";" + str(ti / "lib" / "*"), "NspireNavnetHelper", "--stdio"], ti / "lib"


def powershell_json(script):
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                             "$ErrorActionPreference='Stop'; " + script], capture_output=True, text=True, encoding="utf-8", timeout=20, check=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return json.loads(result.stdout.lstrip('\ufeff') or "[]")


def processes():
    rows = powershell_json("[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); @(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,@{Name='CreationDate';Expression={if ($_.CreationDate) {$_.CreationDate.ToUniversalTime().Ticks.ToString()} else {''}}}) | ConvertTo-Json -Compress")
    return rows if isinstance(rows, list) else [rows]


def require_student_closed(rows=None):
    if any(str(p.get("Name", "")).casefold() == STUDENT.casefold() for p in (processes() if rows is None else rows)):
        raise RuntimeError(f"Close {STUDENT} before starting the bridge: Student Software holds the USB device exclusively.")


def is_server(p):
    # Match the JVM's main class, not a script/editor mentioning its name.
    return str(p.get("Name", "")).lower() in ("java.exe", "javaw.exe") and bool(re.search(r"(?:^|\s)" + re.escape(SERVER) + r"(?:\s|$)", p.get("CommandLine") or ""))


class ServerOwner:
    def __init__(self):
        self.before = {p["ProcessId"] for p in processes() if is_server(p)}

    def cleanup(self, helper_pid):
        rows = processes()
        descendants = {helper_pid}
        for _ in rows:
            added = {p["ProcessId"] for p in rows if p.get("ParentProcessId") in descendants}
            if added <= descendants:
                break
            descendants.update(added)
        for p in rows:
            pid = int(p["ProcessId"])
            if pid not in self.before and pid in descendants and is_server(p):
                # Recheck identity in the same CIM operation that stops it.
                created = str(p["CreationDate"]).replace("'", "''")
                powershell_json(f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; if ($p -and $p.CreationDate.ToUniversalTime().Ticks.ToString() -eq '{created}' -and $p.CommandLine -match '{re.escape(SERVER)}') {{ $result=Invoke-CimMethod -InputObject $p -MethodName Terminate; if ($result.ReturnValue -ne 0) {{ throw 'RemoteNavnetServer termination failed' }}; $deadline=(Get-Date).AddSeconds(3); do {{ $remaining=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; if (-not $remaining -or $remaining.CreationDate.ToUniversalTime().Ticks.ToString() -ne '{created}') {{ break }}; if ((Get-Date) -gt $deadline) {{ throw 'RemoteNavnetServer did not exit' }}; Start-Sleep -Milliseconds 100 }} while ($true) }}; '[]'")
