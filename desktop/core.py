"""NspireAI desktop app core: no Qt here, so every rule is unit-tested.

Start, Stop and Status preserve the Windows launcher behaviour:
  - the bridge runs scripts/win/run_bridge.py with the selected backend
    and the launcher environment
    (PYTHONUNBUFFERED=1, NSPIREAI_NO_TAKEOVER=1, NSPIREAI_FORCE_TAKEOVER=0,
    NSPIREAI_HOME), output appended to <home>/bridge.log, no window;
  - the app talks to it only through the control endpoint (bridge.port +
    bridge.token: "status" and "stop");
  - Stop asks the bridge to stop and waits for it; the bridge refuses while
    the calculator page is open or silent. Nothing is ever killed.
While a start is still waiting for USB (before the bridge has opened
anything), it can be cancelled; the runner itself checks that
it has not got past the USB wait (desktop/runner.py).
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable, Optional

from .support import compatibility

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bridge.control import call as control_call, read_port  # noqa: E402
from bridge.bridge import DEFAULT_OPENAI_MODEL  # noqa: E402
from bridge.chatgpt_auth import API_KEY_FILE, ChatGPTError, CredentialStore  # noqa: E402
from bridge.hostconfig import default_home  # noqa: E402
from bridge.hostlock import InstanceLock, UsbMutex  # noqa: E402
from bridge.localfiles import (BAD_FILE_ERRORS, MAX_ENV_BYTES, MAX_SETTINGS_BYTES,  # noqa: E402
                               read_bytes, read_object, read_web_settings, warn_bad_file)
from bridge.winhost import CLOSE_STUDENT, is_student, run_remote  # noqa: E402

log = logging.getLogger(__name__)
APP_BOOLEAN_SETTINGS = ("start_bridge_on_open", "tray_hint_shown", "use_api_key")

LOG_ROTATE_BYTES = 20 * 1024 * 1024
START_TIMEOUT = 60.0
STOP_TIMEOUT = 30.0
CHECK_TIMEOUT = 60.0
INSTALL_TIMEOUT = 180.0
PAGE_WAIT_SECONDS = 60.0
WAIT_LINE = "waiting for a TI-Nspire CX II on USB"
SETUP_HELP_URL = "https://github.com/InxlingGamer/NspireAI/blob/main/docs/INSTALL.md#"
SETUP_STEPS = (
    ("TI-Nspire Student Software installed and closed", "install-ti-student-software"),
    ("Calculator connected", "connect-the-calculator"),
    ("Ndless files on the calculator", "install-ndless"),
    ("NspireAI on the calculator", "copy-nspireai-to-the-calculator"),
    ("Signed in to ChatGPT or API key saved", "sign-in"),
)
PAGE_NAME = "nspire_ai.tns"
NDLESS_FOLDER = "ndless"
NDLESS_RESOURCES = "ndless_resources.tns"
LAST_CALCULATOR_CHECK_SETTING = "last_calculator_check"
PENDING_COPIES_SETTING = "pending_calculator_copies"
DIFFERENT_PAGES_SETTING = "different_calculator_pages"
INSTALL_JOURNAL = "--retry:"
COPY_INTERRUPTED = "A copy was interrupted; use Install on calculator again."
NDLESS_HELP = "After a reset, open ndless_installer on the calculator."
OLDER_PAGE_HELP = "An older NspireAI is on the calculator; use Install on calculator"
CHECK_FIRST = "Run Check calculator before installing."
RECHECK_PAGE = "Run Check calculator before replacing NspireAI."
PAGE_DIFFERS = "A different NspireAI file is on the calculator. Use Install on calculator again to replace it."
DIFFERENT_CALCULATOR = "A different calculator is connected; check it again"
STOP_BRIDGE_FIRST = "Stop the bridge first"
COPYING_CALCULATOR_FILES = "Copying files… press OK on the calculator if it asks"
CALCULATOR_READBACK_TIMEOUT = "The calculator stopped answering; press OK on it if a message is showing, then try again"
CALCULATOR_REFUSALS = (
    "More than one calculator is connected; unplug the others",
    DIFFERENT_CALCULATOR,
    "The calculator OS changed; check it again",
    "Could not list the calculator files. Run Check calculator.",
    RECHECK_PAGE,
    CALCULATOR_READBACK_TIMEOUT,
)
PAGE_HASH_FORMAT = re.compile(r"[0-9a-f]{64}")
API_MODEL_FORMAT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
PROBLEM = re.compile(r"SEVERE|Traceback|ERR |ERROR|DISCONNECTED|Exception|refus|failed", re.I)
ENV_KEYS = ("CHATGPT_MODEL", "CHATGPT_REASONING", "NSPIREAI_KEEP_AWAKE", "NSPIREAI_EXTRA_PROMPT")
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NEW_PROCESS_GROUP = 0x00000200


def license_file(app_folder: Optional[Path] = None, source_root: Optional[Path] = None) -> Path:
    """Release notices live next to the exe (ROOT is _internal in a frozen app)."""
    folder = Path(app_folder) if app_folder is not None else (
        Path(sys.executable).parent if getattr(sys, "frozen", False) else ROOT)
    notice = folder / "THIRD-PARTY-LICENSES.txt"
    return notice if notice.is_file() else (Path(source_root) if source_root is not None else ROOT) / "NOTICE.md"


def hidden_console():
    """Like start.ps1's "Start-Process -WindowStyle Hidden": a new console whose window
    is hidden. Console programs the bridge starts (the USB probe, TI's Java) share it,
    so no window ever appears. (CREATE_NO_WINDOW would leave the bridge without a
    console, and each of those programs would open a visible one.)"""
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # SW_HIDE
    return dict(creationflags=CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP, startupinfo=info)


class UserError(Exception):
    """A refusal or failure the user can act on; the message says what to do."""


@dataclass
class Status:
    bridge: str = "stopped"          # stopped | starting | waiting | running
    page_state: str = ""             # none | open | closed | silent ("" when not running)
    helper_state: str = ""           # running | restarting
    helper_restarts: int = 0
    reachable: bool = False          # control endpoint answered
    detail: str = ""
    chatgpt_usage_limit_at: Optional[float] = None
    calculator_connected: Optional[bool] = None
    page_seen: bool = False
    calculator_connected_age: Optional[float] = None
    backend: str = ""

    @property
    def page_may_be_open(self) -> bool:
        # "silent" is never "closed" (see the hardware rules in CONTRIBUTING.md).
        return self.bridge == "running" and self.page_state in ("open", "silent")

    @property
    def show_page_hint(self) -> bool:
        age = self.calculator_connected_age
        return bool(self.calculator_connected and not self.page_seen
                    and type(age) in (int, float) and age >= PAGE_WAIT_SECONDS)


@dataclass
class ChatStatus:
    signed_in: bool = False
    email: str = ""
    plan_usage: bool = False
    error: str = ""
    can_forget_account: bool = False
    account: Optional[tuple[str, str]] = None


@dataclass
class StartResult:
    outcome: str                     # already | running | waiting | starting
    message: str
    log_tail: list = field(default_factory=list)


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def runner_command(*args: str) -> list[str]:
    """How to run "<runner> args": the console runner exe when frozen, else python."""
    if frozen():
        return [str(Path(sys.executable).with_name("nspireai-bridge.exe")), *args]
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    return [str(python), str(ROOT / "desktop" / "main.py"), *args]


def script_command(script: str, *args: str) -> list[str]:
    """Run one of the bundled scripts (e.g. scripts/chatgpt.py) the same way."""
    path = ROOT / script
    if frozen():
        return runner_command(str(path), *args)
    return runner_command()[:1] + [str(path), *args]


def calculator_files() -> tuple[Path, Path]:
    if frozen():
        bundle = Path(sys.executable).resolve().parent / "calculator"
        return bundle / PAGE_NAME, bundle / NDLESS_FOLDER
    return ROOT / "src" / "page" / PAGE_NAME, ROOT / "third_party" / "ndless-r2022"


def bundled_ndless_files(folder: Path) -> list[Path]:
    # Keep resources last so an interrupted copy can be retried.
    return sorted((path for path in folder.glob("*.tns") if path.is_file()),
                  key=lambda path: (path.name == NDLESS_RESOURCES, path.name))


def ndless_present(check: dict, files: list[Path]) -> Optional[bool]:
    if check.get("ndlessFolder") is False:
        return False
    names = check.get("ndlessFiles")
    if not files or not isinstance(names, list):
        return None
    present = {name.casefold() for name in names if isinstance(name, str)}
    return all(path.name.casefold() in present for path in files)


def require_install_check(check: dict) -> None:
    verdict = check.get("verdict")
    if verdict in ("unsupported", "unknown"):
        raise UserError(check.get("message") or CHECK_FIRST)
    if verdict not in ("supported", "untested") or not all(
            isinstance(value, str) and value.strip() for value in (check.get("id"), check.get("os"))):
        raise UserError(CHECK_FIRST)


def bundled_page_hash(page: Path) -> str:
    try:
        with page.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        raise UserError("Could not read the bundled NspireAI calculator file.") from None


def setup_steps(*, ti_found: bool, student_running: Optional[bool], connected: Optional[bool],
                check: dict, signed_in: Optional[bool], api_key_saved: bool) -> list[dict]:
    software = False if not ti_found else None if student_running is None else not student_running
    page_file, ndless_folder = calculator_files()
    ndless = ndless_present(check, bundled_ndless_files(ndless_folder)) if check else None
    pending = check.get("pendingCopies")
    pending = [name for name in pending if isinstance(name, str)] if isinstance(pending, list) else []
    if any(name.startswith(NDLESS_FOLDER + "/") for name in pending):
        ndless = False
    page = check.get("page")
    page_help = ""
    if page is True:
        page_hash, size = check.get("pageSha256"), check.get("pageSize")
        page = None
        try:
            if check.get("pageDiffers") is True:
                page = False
            elif page_hash is not None:
                page = page_hash == bundled_page_hash(page_file)
            elif type(size) is int and size >= 0:
                page = size == page_file.stat().st_size
        except (OSError, UserError):
            pass
        if page is False:
            page_help = OLDER_PAGE_HELP
        elif page is True:
            page = not pending
    values = (software, True if check else connected, ndless, page,
              True if api_key_saved else signed_in)
    help_texts = {"install-ndless": NDLESS_HELP, "copy-nspireai-to-the-calculator": page_help}
    return [dict(title=title, anchor=anchor, help=help_texts.get(anchor, ""),
                 state="done" if value is True else
                 "to do" if value is False else "unknown")
            for (title, anchor), value in zip(SETUP_STEPS, values)]


def bridge_restart_pending(bridge: str, backend: str, desired_backend: str, applied, desired) -> bool:
    backend_changed = bool(backend) and backend != desired_backend
    settings_changed = applied is not None and applied != desired
    return bridge == "running" and (backend_changed or settings_changed)


class AppCore:
    def __init__(self, home: Optional[Path] = None, *, control=control_call, winapi=None,
                 popen=subprocess.Popen, clock=time.monotonic, sleep=time.sleep, remote=run_remote):
        self.home = Path(home) if home else default_home()
        self.control = control
        if winapi is None:
            from . import winapi as winapi_module
            winapi = winapi_module
        self.winapi = winapi
        self.popen = popen
        self.clock = clock
        self.sleep = sleep
        self.remote = remote
        self._lock = threading.Lock()
        self._settings_lock = threading.Lock()

    # ----- paths ---------------------------------------------------------

    @property
    def log_path(self) -> Path:
        return self.home / "bridge.log"

    @property
    def child_path(self) -> Path:
        return self.home / "app-bridge.json"

    @property
    def env_path(self) -> Path:
        # bridge.bridge.env_file_path() as the bridge sees it (NSPIREAI_HOME = self.home).
        override = os.environ.get("NSPIREAI_ENV")
        return Path(override) if override else self.home / "env"

    @property
    def context_dir(self) -> Path:
        return self.home / "context"

    # ----- status ----------------------------------------------------------

    def control_status(self) -> dict:
        """Any control-endpoint failure means "not running"."""
        try:
            reply = self.control({"cmd": "status"}, timeout=5, home=self.home, tcp=True)
            return reply if isinstance(reply, dict) else {"ok": False}
        except (OSError, OverflowError, ValueError):
            return {"ok": False, "unreachable": True}

    def status(self) -> Status:
        reply = self.control_status()
        if reply.get("ok"):
            return Status("running", str(reply.get("page_state") or "none"),
                          str(reply.get("helper_state") or "running"),
                          int(reply.get("helper_restarts") or 0), True,
                          chatgpt_usage_limit_at=reply.get("chatgpt_usage_limit_at"),
                          calculator_connected=reply.get("calculator_connected"),
                          page_seen=reply.get("page_seen") is True,
                          calculator_connected_age=reply.get("calculator_connected_age"),
                          backend=reply.get("backend") or "")
        child = self.tracked_child()
        if child:
            waiting = self._waiting_since(child.get("marker", ""))
            return Status("waiting" if waiting else "starting")
        return Status("stopped")

    def student_running(self) -> bool:
        return any(is_student(name) for name in self.winapi.process_names())

    @contextmanager
    def _calculator_access(self):
        with self._lock:
            if self.control_status().get("ok") or self.tracked_child():
                raise UserError(STOP_BRIDGE_FIRST)
            try:
                lock = InstanceLock(self.home / "bridge.lock")
            except BlockingIOError:
                raise UserError(STOP_BRIDGE_FIRST) from None
            with lock:
                try:
                    usb = UsbMutex()
                except BlockingIOError:
                    raise UserError(STOP_BRIDGE_FIRST) from None
                with usb:
                    if self.student_running():
                        raise UserError(CLOSE_STUDENT)
                    yield

    def _calculator_command(self, *args, timeout, **options):
        if self.student_running():
            raise UserError(CLOSE_STUDENT)
        try:
            return self.remote(args, timeout=timeout, **options)
        except subprocess.TimeoutExpired:
            raise UserError("The calculator did not answer in time. Check the USB cable and try again.") from None
        except subprocess.CalledProcessError as exc:
            for line in (exc.output or "").splitlines():
                if line.startswith("ERROR ") and line[6:] in CALCULATOR_REFUSALS:
                    raise UserError(line[6:]) from None
            if args[0] == "check":
                raise UserError("Could not check the calculator. Check the USB cable and try again.") from None
            raise UserError("Could not copy all the files. Check the USB cable and try again.") from None
        except (OSError, RuntimeError) as exc:
            raise UserError(str(exc)) from None

    @staticmethod
    def _check_record(output: str, *, count: int = 1) -> dict:
        try:
            lines = [line[6:] for line in output.splitlines() if line.startswith("CHECK ")]
            if len(lines) != count:
                raise ValueError("missing CHECK record")
            record = json.loads(lines[-1])
            if not isinstance(record, dict):
                raise ValueError("invalid CHECK record")
        except (ValueError, RecursionError):
            raise UserError("The calculator check returned no result. Try again.") from None
        return record

    def _save_calculator_check(self, record: dict, *, installed_page_hash=None) -> dict:
        result = dict(compatibility(record), time=datetime.now().astimezone().isoformat(timespec="seconds"))
        result.update({field: record[field] if type(record.get(field)) is bool else None
                       for field in ("ndlessFolder", "page")})
        identity, names, page_hash, page_size = (record.get(field) for field in
                                                ("id", "ndlessFiles", "pageSha256", "pageSize"))
        files = bundled_ndless_files(calculator_files()[1])
        valid_names = isinstance(names, list) and all(isinstance(name, str) for name in names)
        present = {name.casefold() for name in names} if valid_names else set()
        flags = {path.name: (False if result["ndlessFolder"] is False else
                             path.name.casefold() in present if valid_names else None) for path in files}
        result.update(id=identity if isinstance(identity, str) and identity.strip() else None,
                      ndlessFiles=[name for name, found in flags.items() if found] if valid_names else None,
                      pageSize=page_size if result["page"] is True and type(page_size) is int and page_size >= 0 else None,
                      pageSha256=page_hash if isinstance(page_hash, str) and PAGE_HASH_FORMAT.fullmatch(page_hash) else None)
        self.home.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as stream:
            stream.write("CHECK " + json.dumps({"ndless": flags, "page": result["page"]}) + "\n")
        with self._settings_lock:
            settings = self.app_settings()
            different = settings.get(DIFFERENT_PAGES_SETTING)
            if not isinstance(different, dict):
                different = {}
            previous = settings.get(LAST_CALCULATOR_CHECK_SETTING)
            if isinstance(previous, dict) and previous.get("pageDiffers") is True:
                prior_device = previous.get("id")
                if isinstance(prior_device, str):
                    different.setdefault(prior_device, previous.get("pageSize"))
            device, size = result["id"], result["pageSize"]
            if device in different:
                changed_size = type(different[device]) is int and size is not None and size != different[device]
                verified = installed_page_hash is not None and result["pageSha256"] == installed_page_hash
                if result["page"] is False or changed_size or verified:
                    del different[device]
                else:
                    if different[device] is None:
                        different[device] = size
                    result["pageDiffers"] = True
            if different:
                settings[DIFFERENT_PAGES_SETTING] = different
            else:
                settings.pop(DIFFERENT_PAGES_SETTING, None)
            settings[LAST_CALCULATOR_CHECK_SETTING] = result
            self._write_app_settings(settings)
        return self._check_with_pending_copies(result)

    def last_calculator_check(self) -> dict:
        check = self.app_settings().get(LAST_CALCULATOR_CHECK_SETTING)
        return self._check_with_pending_copies(check) if isinstance(check, dict) else {}

    def _check_with_pending_copies(self, check: dict) -> dict:
        pending = self._pending_copies(check.get("id"))
        if not pending:
            return check
        message = check.get("message")
        message = f"{message}\n{COPY_INTERRUPTED}" if message else COPY_INTERRUPTED
        return dict(check, pendingCopies=list(pending), message=message)

    def check_calculator(self) -> dict:
        with self._calculator_access():
            output = self._calculator_command("check", timeout=CHECK_TIMEOUT)
            return self._save_calculator_check(self._check_record(output))

    def _pending_copies(self, device: Optional[str]) -> dict:
        if not isinstance(device, str):
            return {}
        copies = self.app_settings().get(PENDING_COPIES_SETTING)
        entries = copies.get(device) if isinstance(copies, dict) else None
        if not isinstance(entries, dict):
            return {}
        return {name: digest for name, digest in entries.items()
                if isinstance(digest, str) and PAGE_HASH_FORMAT.fullmatch(digest)}

    def _record_copy(self, device: str, name: str, digest: str, pending: bool) -> None:
        with self._settings_lock:
            settings = self.app_settings()
            copies = settings.get(PENDING_COPIES_SETTING)
            if not isinstance(copies, dict):
                copies = {}
            entries = copies.get(device)
            if not isinstance(entries, dict):
                entries = {}
            if pending:
                entries[name] = digest
                copies[device] = entries
            elif entries.get(name) == digest:
                del entries[name]
                if not entries:
                    del copies[device]
            else:
                return
            settings[PENDING_COPIES_SETTING] = copies
            self._write_app_settings(settings)

    def _page_replacement_needed(self, check: dict, page: Path, page_hash: str, pending_hash) -> bool:
        """Whether copying the page would overwrite a different file. Check reads only the
        page's size (reading the file pops a dialog on the calculator); the install helper
        hashes it and refuses a same-size file with other content, which we remember."""
        if check.get("page") is not True:
            return False
        if pending_hash is not None:
            return pending_hash != page_hash
        if check.get("pageDiffers") is True:
            return True
        if check.get("pageSha256") is not None:
            return check["pageSha256"] != page_hash
        size = check.get("pageSize")
        try:
            return type(size) is int and size != page.stat().st_size
        except OSError:
            raise UserError("Could not read the bundled NspireAI calculator file.") from None

    def confirm_page_replacement(self, check: dict) -> bool:
        page = calculator_files()[0]
        saved = self.last_calculator_check()
        if saved.get("id") == check.get("id") and saved.get("pageDiffers") is True:
            check = saved
        pending_hash = self._pending_copies(check.get("id")).get(PAGE_NAME)
        return self._page_replacement_needed(check, page, bundled_page_hash(page), pending_hash)

    def install_calculator(self, progress: Callable[[str], None], *, replace_page: bool = False) -> dict:
        with self._calculator_access():
            check = self.last_calculator_check()
            require_install_check(check)
            page, ndless = calculator_files()
            if not page.is_file():
                raise UserError("The NspireAI calculator file is missing.")
            page_hash = bundled_page_hash(page)
            device = check["id"]
            pending = self._pending_copies(device)
            replacement_needed = self._page_replacement_needed(check, page, page_hash, pending.get(PAGE_NAME))
            if replacement_needed and not replace_page:
                raise UserError(RECHECK_PAGE)
            files = bundled_ndless_files(ndless)
            if ndless / NDLESS_RESOURCES not in files:
                raise UserError("The bundled Ndless files are missing.")
            names = [PAGE_NAME, *(f"{NDLESS_FOLDER}/{path.name}" for path in files)]
            retries = INSTALL_JOURNAL + ":".join(f"{pending[name]}={name}" for name in names if name in pending)

            def record_copy(started, name, digest):
                if (name not in names or not PAGE_HASH_FORMAT.fullmatch(digest)
                        or (name == PAGE_NAME and digest != page_hash)):
                    raise UserError("The calculator helper returned an invalid copy record.")
                self._record_copy(device, name, digest, started)

            progress(COPYING_CALCULATOR_FILES)
            try:
                output = self._calculator_command("install", device, check["os"], str(page),
                                                  "true" if replacement_needed else "false", retries,
                                                  *map(str, files), timeout=INSTALL_TIMEOUT, on_copy=record_copy)
            except UserError as exc:
                if str(exc) != RECHECK_PAGE or replacement_needed:
                    raise
                with self._settings_lock:
                    settings = self.app_settings()
                    saved = settings.get(LAST_CALCULATOR_CHECK_SETTING)
                    if isinstance(saved, dict) and saved.get("id") == device:
                        saved.update(page=True, pageSha256=None, pageDiffers=True)
                        self._write_app_settings(settings)
                raise UserError(PAGE_DIFFERS) from None
            try:
                record = self._check_record(output, count=2)
            except UserError:
                raise UserError("The files were copied, but the final check failed. Run Check calculator.") from None
            if record.get("id") != check["id"]:
                raise UserError(DIFFERENT_CALCULATOR)
            result = self._save_calculator_check(record, installed_page_hash=page_hash)
            if (result["page"] is not True or result["pageSha256"] != page_hash
                    or ndless_present(result, files) is not True):
                raise UserError("Could not confirm all the files after the copy. Run Check calculator.")
            return result

    # ----- the launcher we started (kept across app restarts) ---------------

    def tracked_child(self) -> Optional[dict]:
        try:
            child = read_object(self.child_path, MAX_SETTINGS_BYTES)
            pid, created = child.get("pid"), child.get("created")
            if type(pid) is not int or pid <= 0 or type(created) is not int or created < 0:
                raise ValueError("invalid bridge process record")
        except FileNotFoundError:
            return None
        except BAD_FILE_ERRORS:
            warn_bad_file(log, self.child_path)
            return None
        if self.winapi.process_alive(pid, created):
            return child
        try:
            self.child_path.unlink()
        except OSError:
            pass
        return None

    def _remember_child(self, pid: int, marker: str) -> None:
        created = 0
        try:
            with self.winapi.ProcessHandle(pid) as handle:
                created = handle.creation_time()
        except OSError:
            pass
        self.child_path.write_text(json.dumps({"pid": pid, "created": created, "marker": marker}), encoding="utf-8")

    # ----- log -------------------------------------------------------------

    def log_lines(self, limit: int = 500, max_bytes: int = 512 * 1024) -> list[str]:
        try:
            with self.log_path.open("rb") as stream:
                stream.seek(0, 2)
                size = stream.tell()
                stream.seek(max(0, size - max_bytes))
                data = stream.read()
        except OSError:
            return []
        lines = data.decode("utf-8", errors="replace").splitlines()
        if size > max_bytes and lines:
            lines = lines[1:]  # the first line is probably cut
        return [line.lstrip("﻿") for line in lines[-limit:]]

    def _waiting_since(self, marker: str) -> bool:
        """The log shows the USB wait line after this launch's marker."""
        if not marker:
            return False
        lines = self.log_lines(limit=100, max_bytes=64 * 1024)
        try:
            index = len(lines) - 1 - lines[::-1].index(marker)
        except ValueError:
            return False
        return any(line.startswith(WAIT_LINE) for line in lines[index + 1:])

    # ----- start (start.ps1) -------------------------------------------------

    def start(self, progress: Callable[[str], None] = lambda text: None) -> StartResult:
        with self._lock:
            if self.control_status().get("ok"):
                return StartResult("already", "Bridge is already running.")
            if self.tracked_child():
                return StartResult("waiting", "The bridge is already starting.")
            if self.student_running():
                raise UserError(CLOSE_STUDENT + ".")
            backend, api_env = self._bridge_backend()
            self.home.mkdir(parents=True, exist_ok=True)
            try:
                if self.log_path.stat().st_size > LOG_ROTATE_BYTES:
                    os.replace(self.log_path, self.log_path.with_name("bridge.log.old"))
            except FileNotFoundError:
                pass
            marker = f"=== bridge start {datetime.now():%Y-%m-%d %H:%M:%S} (app) ==="
            with self.log_path.open("a", encoding="utf-8", newline="\r\n") as stream:
                stream.write(marker + "\n")
            env = dict(os.environ, PYTHONUNBUFFERED="1", NSPIREAI_NO_TAKEOVER="1",
                       NSPIREAI_FORCE_TAKEOVER="0", NSPIREAI_HOME=str(self.home))
            env = {key: value for key, value in env.items()
                   if key.upper() not in ("OPENAI_API_KEY", "OPENAI_LOG")}
            env.update(api_env)
            with self.log_path.open("ab") as output:
                process = self.popen(runner_command("--bridge", backend), cwd=str(ROOT), env=env,
                                     stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                     close_fds=True, **hidden_console())
            self._remember_child(process.pid, marker)
            progress("starting")
            deadline = self.clock() + START_TIMEOUT
            while True:
                if self.control_status().get("ok"):
                    return StartResult("running", "Bridge running. Open nspire_ai on the calculator.")
                if process.poll() is not None:
                    tail = self.log_lines(limit=15)
                    raise UserError("The bridge stopped while starting. The last log lines say why:\n"
                                    + "\n".join(tail))
                if self._waiting_since(marker):
                    progress("waiting")
                    return StartResult("waiting", "Waiting for the calculator: plug it in (USB).")
                if self.clock() >= deadline:
                    return StartResult("starting", "The bridge is still starting. Check the log if this takes long.")
                self.sleep(1)

    # ----- stop (stop.ps1) ---------------------------------------------------

    def stop(self) -> str:
        with self._lock:
            if not self.control_status().get("ok"):
                child = self.tracked_child()
                if child:
                    return self._cancel_start(child)
                return "Bridge is not running."
            try:
                port = read_port(self.home)
            except (OSError, OverflowError, ValueError):
                raise UserError("Cannot identify the bridge process. Try Stop again.")
            pid = self.winapi.listening_pid(port)
            if not pid:
                raise UserError("Cannot identify the bridge process. Try Stop again.")
            # Hold the process before asking it to stop, so the pid cannot be reused.
            with self.winapi.ProcessHandle(pid) as process:
                try:
                    reply = self.control({"cmd": "stop"}, timeout=5, home=self.home, tcp=True)
                except (OSError, OverflowError, ValueError):
                    raise UserError("The bridge did not answer. Try Stop again.")
                if not reply.get("ok"):
                    raise UserError("The calculator page may still be open. Press Esc on the calculator "
                                    "to close NspireAI, then stop again.")
                if not process.wait(STOP_TIMEOUT):
                    raise UserError("The bridge is still shutting down. Check the status and the log; "
                                    "no process was killed.")
            try:
                self.child_path.unlink()
            except OSError:
                pass
            return "Bridge stopped."

    def _cancel_start(self, child: dict) -> str:
        """Ask our own runner, still in the USB wait, to give up (desktop/runner.py)."""
        pid = int(child["pid"])
        flag = self.home / f".cancel-start-{pid}"
        flag.write_text("cancel", encoding="ascii")
        try:
            with self.winapi.ProcessHandle(pid) as process:
                if process.wait(5):
                    return "Start cancelled."
        except OSError:
            # Only "it is gone" counts as cancelled; any other failure is reported.
            if not self.winapi.process_alive(pid, int(child.get("created") or 0) or None):
                return "Start cancelled."
            raise UserError("Could not check the bridge process. Look at the log, then try again.")
        finally:
            try:
                flag.unlink()
            except OSError:
                pass
        raise UserError("The bridge has got past the USB wait and is starting; stop it once it is running.")

    # ----- ChatGPT account -----------------------------------------------------

    def chat_status(self) -> ChatStatus:
        """Same fields as "chatgpt.py status" (read in-process; no tokens leave it)."""
        store = None
        try:
            from bridge.chatgpt_auth import CredentialStore, DIRECT_SCOPE
            store = CredentialStore(self.home / "chatgpt")
            with store.locked():
                record = store.load()
            signed_in = bool(record.get("refresh_token"))
            return ChatStatus(signed_in, str(record.get("email") or ""),
                              DIRECT_SCOPE in record.get("scopes", []),
                              can_forget_account=bool(record.get("client_id") or record.get("subject")),
                              account=(record["client_id"], record.get("subject", "")) if signed_in else None)
        except Exception as exc:  # never let a damaged token file break the window
            return ChatStatus(error=f"{type(exc).__name__}: {exc}",
                              can_forget_account=store is not None and store.has_saved_account())

    def models(self) -> list[tuple[str, str]]:
        from bridge.chatgpt_auth import ChatGPTAuth
        from bridge.chatgpt_backend import ChatGPTPlanBackend
        from bridge.chatgpt_auth import CredentialStore
        backend = ChatGPTPlanBackend(auth=ChatGPTAuth(store=CredentialStore(self.home / "chatgpt")))
        return [(m["display_name"], m["slug"]) for m in backend.list_models()]

    # ----- OpenAI API credentials and desktop backend selection -----------------

    @property
    def api_key_path(self) -> Path:
        return self.home / "chatgpt" / API_KEY_FILE

    def api_key_stamp(self) -> Optional[int]:
        try:
            return self.api_key_path.stat().st_mtime_ns
        except OSError:
            return None

    def save_api_key(self, key: str) -> None:
        try:
            CredentialStore(self.api_key_path.parent).save_api_key(key)
        except (ChatGPTError, ValueError) as exc:
            raise UserError(str(exc)) from None

    def remove_api_key(self) -> None:
        try:
            CredentialStore(self.api_key_path.parent).remove_api_key()
        except ChatGPTError as exc:
            raise UserError(str(exc)) from None

    def set_api_model(self, model: str) -> None:
        if model and not API_MODEL_FORMAT.fullmatch(model):
            raise UserError("Enter a valid OpenAI model name.")
        self.set_app_setting("api_model", model)

    def api_model(self, settings: dict) -> str:
        model = settings.get("api_model")
        return model if isinstance(model, str) and API_MODEL_FORMAT.fullmatch(model) else DEFAULT_OPENAI_MODEL

    def _bridge_backend(self) -> tuple[str, dict]:
        settings = self.app_settings()
        if not settings.get("use_api_key"):
            return "chatgpt", {}
        try:
            key = CredentialStore(self.api_key_path.parent).load_api_key()
        except ChatGPTError as exc:
            raise UserError(str(exc)) from None
        if not key:
            raise UserError("Save an OpenAI API key in Settings first.")
        return "openai", {"OPENAI_API_KEY": key, "OPENAI_MODEL": self.api_model(settings)}

    # ----- env file settings (read by the bridge when it starts) -----------------

    def env_values(self) -> dict[str, str]:
        from bridge.bridge import read_env_file
        return read_env_file(self.env_path)

    def set_env_value(self, key: str, value: Optional[str]) -> None:
        """Set or (None) remove KEY in the env file; other lines stay as they are."""
        if key not in ENV_KEYS:
            raise ValueError(key)
        if key == "NSPIREAI_EXTRA_PROMPT" and value is not None:
            if any(ord(char) < 32 and char not in "\n\r\t\v\f\x1c\x1d\x1e" for char in value):
                raise ValueError("extra instructions contain a control character")
            # One physical env line prevents instructions from becoming env keys.
            value = json.dumps(value.replace("\r\n", "\n").replace("\r", "\n"), ensure_ascii=True)
        elif value is not None and not re.fullmatch(r"[A-Za-z0-9._:-]+", value):
            raise ValueError(f"unexpected value for {key}: {value!r}")
        path = self.env_path
        try:
            data = read_bytes(path, MAX_ENV_BYTES).decode("utf-8")
            lines = [line.removesuffix("\r") for line in data.split("\n")]
            if lines and not lines[-1]:
                lines.pop()
        except FileNotFoundError:
            lines = []
        except BAD_FILE_ERRORS:
            warn_bad_file(log, path)
            raise UserError("Couldn't read the env file.") from None
        pattern = re.compile(r"^\s*(?:export\s+)?" + re.escape(key) + r"=")
        kept = [line for line in lines if not pattern.match(line)]
        if value is not None:
            kept.append(f"{key}={value}")
        encoded = "".join(line + "\n" for line in kept).encode("utf-8")
        if len(encoded) > MAX_ENV_BYTES:
            raise UserError("Extra instructions are too long")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    # ----- bridge settings.json (menu 7 on the calculator writes the same key) ----

    def web_enabled(self) -> bool:
        return read_web_settings(self.home / "settings.json", log).get("web", True) is True

    def set_web(self, enabled: bool) -> None:
        """Only while the bridge is stopped: a running bridge keeps its own copy."""
        if self.control_status().get("ok") or self.tracked_child():
            raise UserError("Stop the bridge first, or use menu 7 on the calculator.")
        path = self.home / "settings.json"
        settings = read_web_settings(path, log)
        settings["web"] = bool(enabled)
        temporary = self.home / ".settings.json.tmp"
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(settings, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(temporary, path)
        except OSError as exc:
            raise UserError("Could not save the web setting") from exc

    # ----- app settings (the app's own file) ----------------------------------

    @property
    def app_settings_path(self) -> Path:
        return self.home / "app.json"

    def app_settings(self) -> dict:
        try:
            settings = read_object(self.app_settings_path, MAX_SETTINGS_BYTES)
            for key in APP_BOOLEAN_SETTINGS:
                if key in settings and type(settings[key]) is not bool:
                    warn_bad_file(log, self.app_settings_path)
                    settings.pop(key)
            return settings
        except FileNotFoundError:
            return {}
        except BAD_FILE_ERRORS:
            warn_bad_file(log, self.app_settings_path)
            return {}

    def set_app_setting(self, key: str, value) -> None:
        with self._settings_lock:
            settings = self.app_settings()
            settings[key] = value
            self._write_app_settings(settings)

    def _write_app_settings(self, settings: dict) -> None:
        content = json.dumps(settings, indent=1, sort_keys=True)
        if len(content) > MAX_SETTINGS_BYTES:
            raise UserError("The app settings file is too large to save.")
        self.home.mkdir(parents=True, exist_ok=True)
        temporary = self.app_settings_path.with_name("app.json.tmp")
        temporary.write_text(content, encoding="utf-8", newline="\n")
        os.replace(temporary, self.app_settings_path)

    # ----- context packs ---------------------------------------------------------------

    def context_packs(self) -> list[dict]:
        """Every context pack folder, with the bridge's own view of its text (ContextPacks)."""
        from bridge.contextpacks import ContextPacks
        from bridge.wordcomplete import CONTEXT_SUFFIXES
        packs = {pack.name: pack for pack in ContextPacks(self.home).list()}
        result = []
        if self.context_dir.is_dir():
            for folder in sorted((p for p in self.context_dir.iterdir() if p.is_dir() and not p.name.startswith(".")),
                                 key=lambda p: (p.name.casefold(), p.name)):
                pack = packs.get(folder.name)
                files = pack.files if pack else sorted(
                    p.relative_to(folder).as_posix() for p in folder.rglob("*")
                    if p.is_file() and p.suffix.lower() in CONTEXT_SUFFIXES)
                result.append(dict(name=folder.name, path=str(folder), files=list(files),
                                   tokens=pack.tokens if pack else 0, cut=bool(pack and pack.truncated)))
        return result

    @staticmethod
    def check_pack_name(name: str) -> str:
        name = name.strip()
        if not name:
            raise UserError("Type a name for the context pack.")
        if name.startswith(".") or name.endswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
            raise UserError('A context pack name cannot contain < > : " / \\ | ? * or start or end with a dot.')
        if name.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                                          *(f"LPT{i}" for i in range(1, 10))}:
            raise UserError("Windows does not allow that name; choose another.")
        if len(name) > 60:
            raise UserError("Use a shorter name (60 characters at most).")
        return name

    def add_context_pack(self, name: str, files: list[str]) -> Path:
        name = self.check_pack_name(name)
        folder = self.context_dir / name
        if folder.exists():
            raise UserError(f"A context pack named {name} already exists. Add files to it instead.")
        folder.mkdir(parents=True)
        self.add_files(name, files)
        return folder

    def add_files(self, name: str, files: list[str]) -> int:
        from bridge.wordcomplete import CONTEXT_SUFFIXES
        folder = self.context_dir / self.check_pack_name(name)
        if not folder.is_dir():
            raise UserError(f"The context pack {name} no longer exists.")
        copied = 0
        for source in map(Path, files):
            if source.suffix.lower() not in CONTEXT_SUFFIXES or not source.is_file():
                continue
            target = folder / source.name
            number = 2
            while target.exists():
                target = folder / f"{source.stem} ({number}){source.suffix}"
                number += 1
            shutil.copy2(source, target)
            copied += 1
        return copied

    def remove_context_pack(self, name: str) -> None:
        folder = self.context_dir / self.check_pack_name(name)
        if folder.resolve().parent != self.context_dir.resolve() or not folder.is_dir():
            raise UserError(f"The context pack {name} no longer exists.")
        if not self.winapi.recycle(str(folder)):
            raise UserError(f"Could not move {name} to the Recycle Bin. Is a file in it open?")

    # ----- shortcuts (replace Setup's three script shortcuts) --------------------------

    def update_shortcuts(self, exe: Path, run=subprocess.run) -> bool:
        """Start menu + desktop shortcut to <exe>; remove Setup's NspireAI Start/Stop/Status
        desktop shortcuts (only those names, only when they point at an NspireAI .cmd).
        Runs once per exe location (a new version extracted elsewhere updates them)."""
        exe = Path(exe).resolve()
        if self.app_settings().get("shortcuts_for") == str(exe):
            return False
        script = (
            "$ErrorActionPreference='Stop'; $shell=New-Object -ComObject WScript.Shell;"
            "$desktop=[Environment]::GetFolderPath('Desktop'); $programs=[Environment]::GetFolderPath('Programs');"
            "foreach ($n in @('NspireAI Start','NspireAI Stop','NspireAI Status')) {"
            " $p=Join-Path $desktop ($n+'.lnk');"
            " if (Test-Path -LiteralPath $p) { $t=$shell.CreateShortcut($p).TargetPath;"
            "  if ($t -like '*NspireAI*.cmd') { Remove-Item -LiteralPath $p } } };"
            "foreach ($dir in @($programs,$desktop)) {"
            " $link=$shell.CreateShortcut((Join-Path $dir 'NspireAI.lnk'));"
            " $link.TargetPath=$env:NSPIREAI_LNK_TARGET; $link.WorkingDirectory=$env:NSPIREAI_LNK_DIR;"
            " $link.IconLocation=$env:NSPIREAI_LNK_TARGET+',0'; $link.Description='NspireAI: calculator chat bridge'; $link.Save() }"
        )
        run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], check=True,
            capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW,
            env=dict(os.environ, NSPIREAI_LNK_TARGET=str(exe), NSPIREAI_LNK_DIR=str(exe.parent)))
        self.set_app_setting("shortcuts_for", str(exe))
        return True

    # ----- diagnostics -------------------------------------------------------------

    def diagnostics(self, version: dict) -> str:
        """For pasting into a chat: status, versions, last log lines. No tokens or env values."""
        status = self.control_status()
        chat = self.chat_status()
        lines = [
            "NspireAI diagnostics " + datetime.now().astimezone().isoformat(timespec="seconds"),
            "version: " + json.dumps(version),
            "bridge status: " + json.dumps(status),
            "chatgpt: " + json.dumps(dict(signed_in=chat.signed_in, plan_usage=chat.plan_usage, error=chat.error)),
            "api key: " + ("set" if self.api_key_stamp() is not None else "not set"),
            "env keys set: " + (", ".join(sorted(self.env_values())) or "none"),
            "log: " + str(self.log_path),
            "--- last 200 log lines ---",
            *self.log_lines(limit=200),
        ]
        from bridge.chatgpt_auth import redact_text
        text = "\n".join(lines)
        if chat.email:
            text = re.sub(re.escape(chat.email), "[email]", text, flags=re.I)
        home = str(Path.home())
        for path in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
            text = re.sub(re.escape(path), lambda _: "%USERPROFILE%", text, flags=re.I)
            # JSON diagnostics can contain escaped Windows paths too.
            text = re.sub(re.escape(path.replace("\\", "\\\\")), lambda _: "%USERPROFILE%", text, flags=re.I)
        text = re.sub(r"(?i)(https?://[^\s\"'<>?#]+)\?[^\s\"'<>#]*", r"\1?[query]", text)
        return redact_text(text)


def is_problem(line: str) -> bool:
    return bool(PROBLEM.search(line))
