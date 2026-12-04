"""Native Windows TI runtime discovery and owned RemoteNavnetServer cleanup.

No USB calls occur during discovery, compilation or process enumeration.
"""
from __future__ import annotations
import ctypes
from ctypes import wintypes
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

SERVER = "com.ti.eps.navnet.server.RemoteNavnetServer"
STUDENT = "ti-nspire*student software.exe"
STUDENT_EDITIONS = ("TI-Nspire CX CAS Student Software", "TI-Nspire CX Student Software")
CLOSE_STUDENT = "Close TI-Nspire Student Software first"
HELPER_MAIN = "NspireNavnetHelper"
REMOTE_MAIN = "NspireRemoteControl"
REMOTE_CLASSES = (REMOTE_MAIN + ".class", REMOTE_MAIN + "$Check.class", "CalculatorInstall.class",
                  "CalculatorInstall$FileAction.class")
COPY_PENDING = b"COPY_PENDING "
COPY_VERIFIED = b"COPY_VERIFIED "
COPY_ACK = b"OK\n"
REMOTE_POLL_SECONDS = 0.05


def is_student(name: str) -> bool:
    return fnmatch.fnmatchcase(name.casefold(), STUDENT)


def registry_installs():
    import winreg
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive, view in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                       (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                       (winreg.HKEY_CURRENT_USER, 0)):
        try:
            with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, i)) as item:
                            name = winreg.QueryValueEx(item, "DisplayName")[0]
                            if not isinstance(name, str):
                                continue
                            display_name = name.casefold()
                            if "ti-nspire" not in display_name or "student software" not in display_name:
                                continue
                            path = winreg.QueryValueEx(item, "InstallLocation")[0]
                            if not isinstance(path, str) or not path.strip().strip('"'):
                                continue
                            location = Path(os.path.expandvars(path.strip().strip('"')))
                            if not location.is_absolute():
                                continue
                            yield location
                            # A parent installation path can accompany a display name
                            # that contains a version suffix.
                            yield location / name
                            for edition in STUDENT_EDITIONS:
                                if edition.casefold() in display_name and edition != name:
                                    yield location / edition
                    except OSError:
                        continue
        except OSError:
            continue


def locate_ti_home() -> Path:
    override = os.environ.get("NSPIRE_TI_HOME")
    program_dirs = dict.fromkeys(filter(None, (os.environ.get("ProgramW6432"),
                                os.environ.get("ProgramFiles", r"C:\Program Files"),
                                os.environ.get("ProgramFiles(x86)"))))
    candidates = [Path(override)] if override else [
        Path(base) / "TI Education" / edition for base in program_dirs for edition in STUDENT_EDITIONS]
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


def compile_helper(javac, ti, build, sources):
    build.mkdir(parents=True, exist_ok=True)
    subprocess.run([javac, "--release", "22", "-cp", str(ti / "lib" / "*"),
                    "-d", str(build), *map(str, sources)], check=True)


def helper_command(repo: Path = None, *, remote_args=None):
    repo = repo or Path(__file__).resolve().parents[1]
    ti = locate_ti_home()
    java = Path(os.environ.get("NSPIRE_HOST_JAVA", str(ti / "jre" / "bin" / "java.exe")))
    if not java.is_file():
        raise RuntimeError(f"TI Java runtime missing: {java}")
    source = repo / "bridge" / "nspire-navnet-helper"
    frozen = getattr(sys, "frozen", False)
    build = source / "build"
    if not frozen:
        build = Path(os.environ.get("NSPIRE_NAVNET_JAVA_HELPER", str(build))).resolve()
    usable = all((build / name).is_file() for name in (HELPER_MAIN + ".class", *REMOTE_CLASSES))
    if frozen:
        if not usable:
            raise RuntimeError("Bundled Java helper files are missing. Extract the app again.")
    else:
        sources = sorted(source.glob("*.java"))
        classes = list(build.glob("*.class"))
        stale = not usable or (sources and min(p.stat().st_mtime for p in classes) <
                               max(p.stat().st_mtime for p in sources))
        if stale:
            javac = locate_javac()
            if javac and sources:
                compile_helper(javac, ti, build, sources)
            elif not usable:
                raise RuntimeError("No prebuilt Java helper classes and no javac found; set NSPIRE_JAVAC or JAVA_HOME to a JDK (22 or newer)")
    args = [HELPER_MAIN, "--stdio"] if remote_args is None else [REMOTE_MAIN, *remote_args]
    return [str(java.resolve()), "-cp", str(build) + ";" + str(ti / "lib" / "*"), *args], ti / "lib"


REMOTE_STDERR_TAIL_BYTES = 4096


def _wait_remote_copy(process, output_path, command, timeout, on_copy):
    deadline = time.monotonic() + timeout
    partial = b""
    with open(output_path, "rb") as reader:
        while True:
            exit_code = process.poll()
            while chunk := reader.readline():
                partial += chunk
                if not partial.endswith(b"\n"):
                    break
                if partial.startswith((COPY_PENDING, COPY_VERIFIED)):
                    event, digest, name = partial.split(b" ", 2)
                    pending = event == COPY_PENDING.rstrip()
                    on_copy(pending, json.loads(name), digest.decode("ascii"))
                    if pending and exit_code is None:
                        process.stdin.write(COPY_ACK)
                        process.stdin.flush()
                partial = b""
            if exit_code is not None:
                return exit_code
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            time.sleep(min(remaining, REMOTE_POLL_SECONDS))


def run_remote(args, *, timeout, on_copy=None):
    command, cwd = helper_command(remote_args=args)
    owner = ServerOwner()
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("OPENAI_", "NSPIREAI_", "CHATGPT_"))}
    # A detached TI server can outlive the CLI. Waiting on the Java process
    # avoids holding the timeout open on a pipe inherited by that server.
    capture = (tempfile.NamedTemporaryFile(delete_on_close=False) if on_copy
               else tempfile.TemporaryFile())
    # TI's NavNet client misbehaves with stderr on the null device (installs exited
    # 1 with no output on a real CX II CAS, 2026-12-03), so keep it in a file; its
    # last lines also explain a failure.
    with capture as output, tempfile.TemporaryFile() as errors:
        stdin = subprocess.PIPE if on_copy else subprocess.DEVNULL
        with subprocess.Popen(command, cwd=cwd, env=env, stdin=stdin,
                              stdout=output, stderr=errors,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            try:
                if on_copy:
                    exit_code = _wait_remote_copy(process, output.name, command, timeout, on_copy)
                else:
                    exit_code = process.wait(timeout=timeout)
            except BaseException:
                process.kill()
                process.wait()
                raise
            finally:
                owner.cleanup(process.pid)
        output.seek(0)
        text = output.read().decode("utf-8", errors="replace")
        if exit_code:
            errors.seek(max(0, errors.seek(0, os.SEEK_END) - REMOTE_STDERR_TAIL_BYTES))
            raise subprocess.CalledProcessError(exit_code, command, output=text,
                                                stderr=errors.read().decode("utf-8", errors="replace"))
        return text


def powershell_json(script):
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                             "$ErrorActionPreference='Stop'; " + script], capture_output=True, text=True, encoding="utf-8", timeout=20, check=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return json.loads(result.stdout.lstrip('\ufeff') or "[]")


def processes():
    rows = powershell_json("[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); @(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,@{Name='CreationDate';Expression={if ($_.CreationDate) {$_.CreationDate.ToUniversalTime().Ticks.ToString()} else {''}}}) | ConvertTo-Json -Compress")
    return rows if isinstance(rows, list) else [rows]


def require_student_closed(rows=None):
    if any(is_student(str(p.get("Name", ""))) for p in (processes() if rows is None else rows)):
        raise RuntimeError(f"{CLOSE_STUDENT}. Student Software holds the USB device exclusively.")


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


def find_server(rows, helper_pid, before, *, shared=False):
    descendants = {helper_pid}
    for _ in rows:
        added = {p["ProcessId"] for p in rows if p.get("ParentProcessId") in descendants}
        if added <= descendants:
            break
        descendants.update(added)
    owned = [p for p in rows if is_server(p) and p["ProcessId"] in descendants]
    if len(owned) == 1:
        return owned[0]
    servers = [p for p in rows if is_server(p)]
    if shared and len(servers) == 1 and servers[0]["ProcessId"] in before:
        return servers[0]
    return None


def wait_server_exit(row, cancel, kernel=None):
    """Wait on one process identity, never on a potentially reused PID."""
    kernel = kernel or ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x00100000 | 0x1000, False, int(row["ProcessId"]))
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # The process disappeared between enumeration and open.
            return True
        raise ctypes.WinError(error)
    try:
        created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                      ctypes.byref(system), ctypes.byref(user)):
            raise ctypes.WinError(ctypes.get_last_error())
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        # CIM uses .NET ticks since year 1 with microsecond precision;
        # FILETIME starts at 1601 and retains the extra 100 ns digit.
        if (ticks + 504911232000000000) // 10 != int(row["CreationDate"]) // 10:
            return True
        while not cancel.is_set():
            result = kernel.WaitForSingleObject(handle, 500)
            if result == 0:
                return True
            if result != 258:
                raise ctypes.WinError(ctypes.get_last_error())
        return False
    finally:
        kernel.CloseHandle(handle)


def watch_server(owner, helper_pid, cancel, on_exit, fast_polls=60,
                 poll_seconds=1.0, slow_seconds=15.0):
    polls = 0
    while not cancel.is_set():
        try:
            row = find_server(processes(), helper_pid, owner.before, shared=polls >= fast_polls)
            if row is not None:
                if wait_server_exit(row, cancel) and not cancel.is_set():
                    on_exit()
                return
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"TI NavNet server watch waiting: {exc}", file=sys.stderr, flush=True)
        polls += 1
        if polls == fast_polls:
            print("TI NavNet server not found; continuing slow discovery", file=sys.stderr, flush=True)
        if cancel.wait(poll_seconds if polls <= fast_polls else slow_seconds):
            return
