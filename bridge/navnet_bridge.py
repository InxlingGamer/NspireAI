"""Persistent Ndless/NavNet bridge.

The helper owns one libnspire USB handle for its whole lifetime.  This process
only translates framed NavNet messages to the selected backend; it never
uploads or downloads a TI document.
"""
from __future__ import annotations

from .hostconfig import default_home

import argparse
import io
import json
import os
import signal
import socket
import socketserver
import secrets
import hmac
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from collections import OrderedDict
from pathlib import Path
from queue import Empty, Queue
from typing import Optional

from .bridge import DEFAULT_OPENAI_MODEL, make_backend, split_think_prefix
from .deadlines import DeadlineReader
from .model_limits import AnswerBudget
from .protocol import (
    OP_ACTION,
    OP_BYE,
    OP_DUMP,
    OP_DUMP_REQ,
    OP_HELLO,
    OP_IME_PICK,
    OP_IME_REQ,
    OP_INJECT,
    OP_PREVIEW_REQ,
    PAGE_PAYLOAD_LIMITS,
    FragmentReassembler,
    decode,
    encode,
    fragment,
)

OP_PING, OP_PONG = 1, 2
PAGE_CLOSE_QUIET_MS = 3000
PAGE_FRESH_SECONDS = 6.0
KEEP_AWAKE_PERIOD = 30.0    # seconds between idle-timer resets; Windows' shortest sleep timeout is 60 s
KEEP_AWAKE_GRACE = 600.0    # a page silent this long no longer keeps the laptop awake
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
OP_REQUEST, OP_RESPONSE, OP_ERROR = 3, 4, 5
OP_CANCEL, OP_NEW = 6, 7
OP_FRAGMENT = 8
# Host cap for legacy text replies (UTF-8 bytes, not characters).
# src/page/page.c has no separate response limit: RX_CAP allows 96 KiB messages.
MAX_RESPONSE_BYTES = 16384
MAX_RECENT_REQUEST_IDS = 1024
MAX_PENDING_QUESTIONS = 8
MAX_PENDING_MENU_ACTIONS = 8
MAX_CONTROL_HANDLERS = 4
CONTROL_READ_SECONDS = 5
MAX_CONTROL_LINE_BYTES = 32 * 1024
MAX_CONTROL_DUMP_SECONDS = 120
MAX_CONTROL_BLOCK_HEIGHT = 3000
MAX_CONTROL_INJECT_BYTES = 4096
HELLO_FIELDS = frozenset(("v", "w", "h", "bpp", "max", "n", "sid", "mv", "st", "sr", "d"))
HEARTBEAT_FIELDS = frozenset(("b", "s", "u", "stall"))
DIAGNOSTIC_VALUE = re.compile(r"[0-9]{1,10}\Z")


def page_diagnostics(payload: bytes, fields, separator: str) -> str:
    result = {}
    for part in payload.decode("ascii", "replace").split(separator):
        name, _, value = part.partition("=")
        if name in fields and DIAGNOSTIC_VALUE.fullmatch(value):
            result[name] = value
    return separator.join(f"{name}={value}" for name, value in result.items())


class RecentRequestIds:
    def __init__(self):
        self.ids = OrderedDict()
        self.lock = threading.Lock()

    def __contains__(self, key):
        with self.lock:
            return key in self.ids

    def add(self, key):
        with self.lock:
            self.ids[key] = None
            self.ids.move_to_end(key)
            if len(self.ids) > MAX_RECENT_REQUEST_IDS:
                self.ids.popitem(last=False)


class BoundedControlHandlers:
    daemon_threads = True

    def __init__(self, *args):
        self.slots = threading.BoundedSemaphore(MAX_CONTROL_HANDLERS)
        super().__init__(*args)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class DaemonWorker:
    """A serial executor whose blocked calls cannot keep the bridge alive."""

    def __init__(self, name):
        self._queue = Queue()
        self._lock = threading.Lock()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def submit(self, function, *args):
        future = Future()
        with self._lock:
            if self._stopped:
                future.cancel()
            else:
                self._queue.put((future, function, args))
        return future

    def _run(self):
        while (work := self._queue.get()) is not None:
            future, function, args = work
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(function(*args))
                except BaseException as exc:
                    future.set_exception(exc)
            del work, future, function, args

    def shutdown(self, wait=True, *, cancel_futures=False):
        with self._lock:
            if not self._stopped:
                self._stopped = True
                if cancel_futures:
                    while True:
                        try:
                            future, _, _ = self._queue.get_nowait()
                        except Empty:
                            break
                        future.cancel()
                self._queue.put(None)
        if wait:
            self._thread.join()


class NavNetBridge:
    def __init__(self, helper: str, backend_name: str, model: str, base_url: Optional[str], timeout: float,
                 *, api_key: Optional[str] = None):
        # Backend configuration can fail (for example, a missing OpenAI key).
        # Do that before opening the USB helper so a startup error cannot leave
        # a Java process holding the calculator interface.
        self.backend = make_backend(backend_name, model, api_key or os.environ.get("OPENAI_API_KEY"),
                                    base_url, timeout)
        self.backend_name = backend_name
        self.server_owner = None
        if os.name == "nt" and helper == "java":
            from .winhost import helper_command, require_student_closed, ServerOwner
            require_student_closed()
            os.environ.setdefault("NSPIRE_CLIENT_SERVICE_ID", "0x5001")
            if os.environ["NSPIRE_CLIENT_SERVICE_ID"] != "0":
                os.environ.setdefault("NSPIRE_NAVNET_INITIAL_READ_DELAY_MS", "0")
            command, cwd = helper_command()
            self.server_owner = ServerOwner()
        else:
            command, cwd = [helper, "--stdio"], None
        self.command, self.cwd = command, cwd
        self._closing = threading.Event()
        self._helper_lock = threading.RLock()
        self._watch_cancel = threading.Event()
        self._retired = None
        self.helper_restarts = 0
        self.helper_state = "running"
        self.restart_delays = (10.0, 20.0, 40.0, 60.0)
        self._failures = 0
        self._restart_attempts = 0
        self._started_at = time.monotonic()
        self.process = self._spawn_helper()
        self.processed = RecentRequestIds()
        self.canceled = RecentRequestIds()
        self.conversation_id: Optional[int] = None
        self.fragments = FragmentReassembler(PAGE_PAYLOAD_LIMITS)
        self.send_lock = threading.Lock()
        self.message_lock = threading.Lock()
        self.executor = DaemonWorker("nspire-ai")
        self._reset_pending = False
        self.in_flight: set[tuple[int, int]] = set()
        self.active_cancellations: set[tuple[int, int]] = set()
        self.request_lock = threading.Lock()
        self.backend_lock = threading.Lock()
        self._closed = False
        self._close_lock = threading.Lock()
        # Protocol 2 (thin-terminal page).  Created on the first HELLO; when
        # the rendering modules are unavailable the page gets plain text.
        self.page_host = None
        self.page_host_lock = threading.Lock()
        # Menu and session actions must stay responsive while a model call
        # occupies the answer worker.
        self.ui_executor = DaemonWorker("nspire-ui")
        self.ui_slots = threading.BoundedSemaphore(MAX_PENDING_MENU_ACTIONS)
        self.page_host_error: Optional[str] = None
        self.page_conversation: Optional[int] = None
        self.page_epoch = None
        self.latest_input = {}
        self.input_lock = threading.Lock()
        self.page_lifecycle = "none"
        self._node_presence = (None, False)  # monotonic connection time, HELLO received
        self.last_rx_at: Optional[float] = None
        self.telemetry = ""
        self.telemetry_at = 0.0
        self.dump_waiters: dict[int, tuple[threading.Event, list]] = {}
        self.control = None

    def _spawn_helper(self):
        env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith(("OPENAI_", "NSPIREAI_", "CHATGPT_"))}
        return subprocess.Popen(
            self.command, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            env=env,
            text=True, encoding="utf-8", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0,
        )

    def send(self, frame: bytes) -> None:
        self.helper_command("SEND " + frame.hex())

    def helper_command(self, line: str) -> None:
        """Drop commands while the helper link is unavailable."""
        if not hasattr(self, "send_lock"):
            self.send_lock = threading.Lock()
        with self.send_lock:
            process = getattr(self, "process", None)
            if (getattr(self, "_closed", False) or
                    getattr(self, "helper_state", "running") != "running" or
                    process is None or process.stdin is None):
                print("helper unavailable; dropping command", file=sys.stderr, flush=True)
                return
            try:
                process.stdin.write(line + "\n")
                process.stdin.flush()
            except (OSError, ValueError):
                print("helper pipe closed; dropping command", file=sys.stderr, flush=True)

    def _stop_helper(self, process) -> None:
        # A write stuck on a full pipe (helper hung) holds send_lock; then
        # skip the polite EOF and terminate below instead of waiting forever.
        if self.send_lock.acquire(timeout=2):
            try:
                if process.stdin is not None:
                    process.stdin.close()
            except (OSError, ValueError):
                pass
            finally:
                self.send_lock.release()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def _retire_helper(self, process) -> None:
        if self._retired is process:
            return
        self._watch_cancel.set()
        self._stop_helper(process)
        if self.server_owner is not None:
            self.server_owner.cleanup(process.pid)
        self._retired = process
        if process.stdout is not None:
            process.stdout.close()

    def _server_exited(self, process) -> None:
        with self._helper_lock:
            if self._closing.is_set() or self.process is not process or self._watch_cancel.is_set():
                return
            print("TI NavNet server exited; restarting helper", file=sys.stderr, flush=True)
            self.helper_state = "restarting"
            self._node_presence = (None, False)
            # Unblock the stdout reader; it owns cleanup and the restart loop.
            self._stop_helper(process)

    def _watch_helper(self, process) -> None:
        if self.server_owner is None:
            return
        from .winhost import watch_server
        threading.Thread(target=watch_server,
                         args=(self.server_owner, process.pid, self._watch_cancel,
                               lambda: self._server_exited(process)),
                         name="nspire-server-watch", daemon=True).start()

    def _restart_helper(self, process) -> bool:
        with self._helper_lock:
            if self._closing.is_set():
                return False
            self.helper_state = "restarting"
            self._node_presence = (None, False)
            if time.monotonic() - self._started_at >= 300:
                self._failures = 0
            self.page_conversation = None
            self.page_epoch = None
            self.fragments = FragmentReassembler(PAGE_PAYLOAD_LIMITS)
        while not self._closing.is_set():
            retired = False
            try:
                with self._helper_lock:
                    if self._closing.is_set():
                        return False
                    self._retire_helper(process)
                    retired = True
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print(f"helper cleanup waiting: {exc}", file=sys.stderr, flush=True)
            delay = self.restart_delays[min(self._failures, len(self.restart_delays) - 1)]
            self._failures += 1
            self._restart_attempts += 1
            print(f"helper restart attempt {self._restart_attempts}: waiting {delay:g} s", file=sys.stderr, flush=True)
            if self._closing.wait(delay):
                return False
            if not retired:
                continue
            try:
                if self.server_owner is not None:
                    from .winhost import require_student_closed
                    require_student_closed()
                with self._helper_lock:
                    if self._closing.is_set():
                        return False
                    self.process = self._spawn_helper()
                    self.helper_restarts += 1
                    self._started_at = time.monotonic()
                    self._watch_cancel = threading.Event()
                    self.helper_state = "running"
                    return True
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print(f"helper restart waiting: {exc}", file=sys.stderr, flush=True)
        return False

    def send_message(self, opcode: int, request_id: int, conversation_id: int, payload: bytes) -> None:
        # One logical message at a time: the page reassembles fragments in a
        # single buffer, so frames of two messages must never interleave
        # (answers, previews and test commands come from different threads).
        if not hasattr(self, "message_lock"):
            self.message_lock = threading.Lock()
        with self.message_lock:
            if self._closing.is_set():
                return
            started = time.monotonic()
            count = 0
            for frame in fragment(opcode, request_id, conversation_id, payload):
                self.send(frame)
                count += 1
            if opcode not in (OP_PING, OP_PONG):
                print(f"TX opcode={opcode} request={request_id} bytes={len(payload)} frames={count} "
                      f"ms={(time.monotonic() - started) * 1000:.0f}", flush=True)

    def run(self) -> int:
        if self.process.stdout is None:
            raise RuntimeError("helper stdout is closed")
        service_id = os.environ.get("NSPIRE_SERVICE_ID", "0x5001")
        print(f"navnet bridge starting: service={service_id}; waiting for helper and calculator", flush=True)
        if os.name == "nt":
            threading.Thread(target=self._keep_awake, name="nspire-awake", daemon=True).start()
        try:
            while not self._closing.is_set():
                process = self.process
                self._watch_helper(process)
                try:
                    self._read_helper(process)
                except (OSError, ValueError):
                    if not self._closing.is_set():
                        raise
                if not self._closing.is_set():
                    if self.helper_state == "running":
                        print("helper stdout ended; restarting helper", file=sys.stderr, flush=True)
                    if not self._restart_helper(process):
                        break
            return 0
        finally:
            self.close()

    def _read_helper(self, process) -> None:
        for line in process.stdout:
            if self._closing.is_set():
                break
            line = line.strip()
            if line == "NODE 1":
                self._failures = 0
                if self._node_presence[0] is None:
                    self._node_presence = (time.monotonic(), False)
            elif line == "NODE 0":
                self._node_presence = (None, False)
            if not line:
                continue
            if not line.startswith("RX "):
                # Preserve helper lifecycle diagnostics. Previously these
                # were silently discarded, making READY/CONNECTED impossible
                # to distinguish from a dead USB path.
                print("helper: " + line, file=sys.stderr, flush=True)
                continue
            try:
                frame = bytes.fromhex(line[3:])
                opcode, request_id, conversation_id, payload = decode(frame)
                # PING/PONG now flow every second as keepalive; only log
                # frames that carry chat traffic.
                if opcode == OP_PONG:
                    # Page telemetry rides on the PONG payload; it
                    # arrives with every keepalive, so keep only the
                    # latest (shown by the control "status" command).
                    fields = page_diagnostics(payload, HEARTBEAT_FIELDS, " ")
                    self.telemetry = f"PONG {fields}" if fields else "PONG"
                    now = time.monotonic()
                    # Log normal heartbeats every 10 s; stall telemetry
                    # must reach the log immediately.
                    if "stall=" in self.telemetry or now - getattr(self, "telemetry_logged", 0.0) >= 10.0:
                        print(f"page {self.telemetry}", flush=True)
                        self.telemetry_logged = now
                    self.telemetry_at = now
                elif opcode not in (OP_PING, OP_FRAGMENT):
                    extra = f" {page_diagnostics(payload, HELLO_FIELDS, ';')}" if opcode == OP_HELLO else ""
                    print(f"RX opcode={opcode} request={request_id} conversation={conversation_id} bytes={len(payload)}{extra}", flush=True)
                self.handle_frame(frame)
            except Exception as exc:
                print(f"navnet frame error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    def close(self) -> None:
        self._closing.set()
        with self._close_lock:
            self._close()

    def _close(self) -> None:
        """Stop the helper and model worker exactly once.

        The bridge is normally stopped with Ctrl-C or SIGTERM from a shell
        script.  Without explicit child cleanup, the Java/Rosetta helper can
        survive its Python parent and keep the TI service/USB interface busy.
        """
        if self._closed:
            return
        self._closed = True
        with self.request_lock:
            self.active_cancellations.update(self.in_flight)
            self.in_flight.clear()
            self._reset_pending = False
        self.ui_executor.shutdown(wait=False, cancel_futures=True)
        self.executor.shutdown(wait=False, cancel_futures=True)
        if self.control is not None:
            server, path = self.control
            server.shutdown()
            server.server_close()
            try:
                path.unlink()
                if getattr(self, "control_tcp", False):
                    (path.parent / "bridge.token").unlink(missing_ok=True)
            except OSError:
                pass
        with self._helper_lock:
            self.helper_state = "restarting"
            self._retire_helper(self.process)

    def stop(self) -> None:
        """Clean shutdown entry point for embedders and console controls."""
        self.close()

    def handle_frame(self, frame: bytes) -> None:
        """Decode one calculator frame and dispatch complete logical messages."""
        opcode, request_id, conversation_id, payload = decode(frame)
        self.last_rx_at = time.monotonic()
        if opcode == OP_FRAGMENT:
            complete = self.fragments.add(conversation_id, request_id, payload)
            if complete is None:
                return
            opcode, payload = complete
        else:
            self.fragments.expire()
        self.handle(opcode, request_id, conversation_id, payload)

    def handle(self, opcode: int, request_id: int, conversation_id: int, payload: bytes) -> None:
        if self._closing.is_set() or opcode == OP_IME_PICK:
            return  # Old pages only. Word suggestions no longer send picks.
        if opcode not in PAGE_PAYLOAD_LIMITS or len(payload) > PAGE_PAYLOAD_LIMITS[opcode]:
            return
        if not hasattr(self, "in_flight"):
            self.in_flight = set()
        if not hasattr(self, "executor"):
            self.executor = DaemonWorker("nspire-ai")
        if not hasattr(self, "backend_lock"):
            self.backend_lock = threading.Lock()
        key = (conversation_id, request_id)
        if opcode == OP_PING:
            self.send_message(OP_PONG, request_id, conversation_id, b"PONG")
            return
        if opcode == OP_PONG:
            return
        if opcode == OP_BYE:
            # The page is closing.  Anything sent while it unregisters its
            # service and frees its image can reach a stale callback and
            # reboot the handheld, so the helper drops the connection and
            # stays silent, then knocks slowly until a page answers again.
            print("page closed (BYE); link quiet for 3 s", flush=True)
            self.page_conversation = None
            self.page_epoch = None
            if self.page_lifecycle != "none":
                self.page_lifecycle = "closed"
            self.helper_command(f"IDLE {PAGE_CLOSE_QUIET_MS}")
            return
        if opcode == OP_HELLO:
            connected_at = getattr(self, "_node_presence", (None, False))[0]
            if connected_at is not None:
                self._node_presence = (connected_at, True)
            if not self.ui_slots.acquire(blocking=False):
                return
            self.page_conversation = conversation_id
            self.page_epoch = object()
            self.page_lifecycle = "open"
            self._schedule_page_control("on_hello", conversation_id, payload)
            return
        if opcode == OP_ACTION:
            if self.page_conversation == conversation_id and self.ui_slots.acquire(blocking=False):
                self._schedule_page_control("on_action", payload)
            return
        if opcode in (OP_PREVIEW_REQ, OP_IME_REQ):
            method = "on_preview" if opcode == OP_PREVIEW_REQ else "on_ime"
            epoch = self.page_epoch
            with self.input_lock:
                previous = self.latest_input.get(method)
                pending = previous is not None and previous[0] is epoch
                self.latest_input[method] = (epoch, request_id, payload)
            if not pending:
                self.ui_executor.submit(self._page_input, method, epoch)
            return
        if opcode == OP_DUMP:
            waiter = getattr(self, "dump_waiters", {}).pop(request_id, None)
            if waiter is not None:
                waiter[1].append(payload)
                waiter[0].set()
            return
        if opcode == OP_CANCEL:
            with self.request_lock:
                self.canceled.add(key)
                if key in self.in_flight:
                    self.active_cancellations.add(key)
            return
        if opcode == OP_NEW:
            # Invalidate work from the old conversation; its late response
            # must never be displayed in the new chat.
            with self.request_lock:
                self.active_cancellations.update(self.in_flight)
            self.conversation_id = conversation_id
            self._queue_backend_reset()
            return
        if opcode != OP_REQUEST:
            return
        budget = AnswerBudget() if self.page_conversation == conversation_id else None
        with self.request_lock:
            if key in self.processed or key in self.canceled or key in self.in_flight:
                return
            busy = len(self.in_flight) >= MAX_PENDING_QUESTIONS
            if not busy:
                self.in_flight.add(key)
        if busy:
            self.send_message(OP_ERROR, request_id, conversation_id, b"Bridge is busy; try again.")
            return
        if self.conversation_id != conversation_id:
            self.conversation_id = conversation_id
            self._queue_backend_reset()
        if budget is not None:
            # Serialize session binding with earlier menu actions on arrival.
            # Only the bound question waits behind earlier model calls.
            self.ui_executor.submit(self._bind_page_request, key, payload, self.page_epoch, budget)
        else:
            self.executor.submit(self._answer, key, payload)

    # ----- protocol 2: thin-terminal page -----------------------------------

    def _page_host(self):
        """The page host, or None when rendering is unavailable."""
        with self.page_host_lock:
            return self._page_host_locked()

    def _page_host_locked(self):
        if self.page_host is None and self.page_host_error is None:
            try:
                from .pagehost import PageHost

                host = PageHost(self.send_message, self.backend)
                host.render.warm_up(host.cfg)
                host.build_screens()
                self.page_host = host
                host.queue_refresh(initial=True)
            except Exception as exc:
                self.page_host_error = f"{type(exc).__name__}: {exc}"
                print(f"page host unavailable, using plain text: {self.page_host_error}",
                      file=sys.stderr, flush=True)
        return self.page_host

    def _page_input(self, method: str, epoch) -> None:
        with self.input_lock:
            pending = self.latest_input.get(method)
            if pending is None or pending[0] is not epoch:
                return
            _, request_id, payload = self.latest_input.pop(method)
        if epoch is self.page_epoch:
            self._page_call(method, request_id, payload)

    def _schedule_page_control(self, method: str, *args) -> None:
        epoch = self.page_epoch

        def run():
            try:
                if epoch is self.page_epoch:
                    self._page_call(method, *args)
            finally:
                self.ui_slots.release()

        try:
            self.ui_executor.submit(run)
        except BaseException:
            self.ui_slots.release()
            raise

    def _page_call(self, method: str, *args) -> None:
        host = self._page_host()
        if host is None:
            return
        try:
            getattr(host, method)(*args)
        except Exception as exc:
            print(f"page host {method} failed: {type(exc).__name__}",
                  file=sys.stderr, flush=True)

    def _request_live(self, key: tuple[int, int]) -> bool:
        with self.request_lock:
            return not self._closing.is_set() and key not in self.active_cancellations and key not in self.canceled \
                and key[0] == self.conversation_id

    def _finish_request(self, key: tuple[int, int]) -> None:
        with self.request_lock:
            self.in_flight.discard(key)
            self.active_cancellations.discard(key)

    def _bind_page_request(self, key, payload, epoch, budget) -> None:
        if epoch is not self.page_epoch or not self._request_live(key):
            self._finish_request(key)
            return
        try:
            host = self._page_host()
            if host is None:
                self.executor.submit(self._answer, key, payload)
            else:
                self.executor.submit(self._page_request, key, payload, host.bind_request(), epoch, budget)
        except Exception as exc:
            print(f"page request binding failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            try:
                if epoch is self.page_epoch and self._request_live(key):
                    self.send_message(OP_ERROR, key[1], key[0], b"Could not open chat.")
            finally:
                self._finish_request(key)

    def _page_request(self, key: tuple[int, int], payload: bytes, binding, epoch, budget=None) -> None:
        conversation_id, request_id = key

        def live():
            return epoch is self.page_epoch and self._request_live(key)

        try:
            with self.backend_lock:
                if live():
                    self.page_host.on_request(request_id, payload, binding, live, budget=budget)
            self.processed.add(key)
        except Exception as exc:
            print(f"page request failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            if live():
                self.send_message(OP_ERROR, request_id, conversation_id, b"Could not answer this question.")
        finally:
            self._finish_request(key)

    # ----- control socket (tests and tools) ---------------------------------

    def inject(self, data: bytes) -> None:
        """Feed key events to the page (see inject_event in page.c)."""
        conversation = self.page_conversation or 0
        for start in range(0, len(data), 200):
            self.send_message(OP_INJECT, 0, conversation, data[start:start + 200])

    def dump_screen(self, timeout: float = 20.0) -> bytes:
        """Fetch the page's framebuffer as PNG bytes."""
        from .pagehost import png_from_rgb565_runs

        request_id = int(time.monotonic() * 1000) & 0x7FFFFFFF
        event, box = threading.Event(), []
        self.dump_waiters[request_id] = (event, box)
        self.send_message(OP_DUMP_REQ, request_id, self.page_conversation or 0, b"")
        if not event.wait(timeout):
            self.dump_waiters.pop(request_id, None)
            raise TimeoutError("the page did not answer the dump request")
        return png_from_rgb565_runs(box[0])[2]

    def wants_awake(self, now: Optional[float] = None) -> bool:
        """True while the calculator page is open and talking to us.

        A page that went quiet for KEEP_AWAKE_GRACE seconds (frozen,
        unplugged without a BYE) no longer holds the laptop awake."""
        if self.page_lifecycle != "open" or self.last_rx_at is None:
            return False
        now = time.monotonic() if now is None else now
        return now - self.last_rx_at <= KEEP_AWAKE_GRACE

    def _keep_awake(self) -> None:
        """Stop Windows from sleeping while the page is open.

        Sleep cuts the USB link to the calculator.  Every 30 s, while the
        page is open, reset the idle timers (SetThreadExecutionState without
        ES_CONTINUOUS, so nothing stays set when the page closes or the
        bridge exits).  NSPIREAI_KEEP_AWAKE: "display" (default: also keeps
        the screen on, which laptops with Modern Standby need, since there
        the screen turning off starts sleep), "system", or "off".  Closing
        the lid still follows the lid setting in Windows.
        """
        mode = os.environ.get("NSPIREAI_KEEP_AWAKE", "display").strip().lower()
        if mode in ("off", "0", "no", "false"):
            return
        flags = ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if mode != "system" else 0)
        try:
            import ctypes

            set_state = ctypes.windll.kernel32.SetThreadExecutionState
        except (ImportError, AttributeError, OSError) as exc:
            print(f"keep-awake unavailable: {exc}", file=sys.stderr, flush=True)
            return
        holding = False
        while not self._closing.wait(KEEP_AWAKE_PERIOD):
            awake = self.wants_awake()
            if awake:
                set_state(flags)
            if awake != holding:
                holding = awake
                print("keep-awake: " + ("holding the laptop awake while the page is open"
                                        if awake else "released"), file=sys.stderr, flush=True)

    def page_state(self, now: Optional[float] = None) -> str:
        if self.page_lifecycle != "open":
            return self.page_lifecycle
        now = time.monotonic() if now is None else now
        if self.last_rx_at is None or now - self.last_rx_at > PAGE_FRESH_SECONDS:
            return "silent"
        return "open"

    def control_command(self, request: dict) -> dict:
        if not isinstance(request, dict):
            return {"ok": False, "error": "control request must be an object"}
        command = request.get("cmd")
        if command == "stop":
            state = self.page_state()
            if state in ("open", "silent") and request.get("force") is not True:
                return {"ok": False, "error": f"page is {state}; close the page with Esc first "
                        "(or use stop --force)", "page_state": state}
            threading.Thread(target=self.stop, name="nspire-stop", daemon=True).start()
            return {"ok": True, "page_state": state}
        if command == "status":
            now = time.monotonic()
            state = self.page_state(now)
            age = now - self.telemetry_at if self.telemetry_at else None
            connected_at, page_seen = getattr(self, "_node_presence", (None, False))
            return {"ok": True, "telemetry": self.telemetry, "telemetry_age": age,
                    "page": state == "open", "page_state": state,
                    "calculator_connected": connected_at is not None, "page_seen": page_seen,
                    "calculator_connected_age": now - connected_at if connected_at is not None else None,
                    "last_rx_age": now - self.last_rx_at if self.last_rx_at is not None else None,
                    "page_host": self.page_host is not None,
                    "page_host_error": self.page_host_error,
                    "helper_restarts": getattr(self, "helper_restarts", 0),
                    "backend": getattr(self, "backend_name", ""),
                    "chatgpt_usage_limit_at": getattr(self.backend, "usage_limit_at", None),
                    "helper_state": getattr(self, "helper_state", "running")}
        if command == "inject":
            data = request.get("data", "")
            if not isinstance(data, str) or len(data) > MAX_CONTROL_INJECT_BYTES:
                return {"ok": False, "error": "invalid inject data length or type"}
            try:
                data = data.encode("latin-1")
            except UnicodeEncodeError:
                return {"ok": False, "error": "inject data must be Latin-1"}
            self.inject(data)
            return {"ok": True}
        if command == "dump":
            path = request.get("path")
            if (not isinstance(path, str) or not Path(path).is_absolute()
                    or Path(path).suffix.lower() != ".png"):
                return {"ok": False, "error": "dump requires an absolute .png path"}
            timeout = request.get("timeout", 20)
            if type(timeout) not in (int, float) or not 0 < timeout <= MAX_CONTROL_DUMP_SECONDS:
                return {"ok": False, "error": "invalid dump timeout"}
            png = self.dump_screen(timeout)
            Path(path).write_bytes(png)
            return {"ok": True, "bytes": len(png)}
        if command == "block":
            height = request.get("height", 120)
            if type(height) is not int or not 1 <= height <= MAX_CONTROL_BLOCK_HEIGHT:
                return {"ok": False, "error": "invalid block height"}
            # Synthetic image block, for throughput measurements.
            from PIL import Image, ImageDraw

            from . import imagecodec
            image = Image.new("L", (320, height), 255)
            draw = ImageDraw.Draw(image)
            for y in range(0, height, 12):
                draw.text((4, y), f"row {y}: the quick brown fox 0123456789", fill=0)
            payload = imagecodec.encode_block(0, image, 0, bpp=4)
            started = time.monotonic()
            self.send_message(10, 0, self.page_conversation or 0, payload)
            return {"ok": True, "bytes": len(payload), "seconds": time.monotonic() - started}
        return {"ok": False, "error": "unknown control command"}

    def start_control(self, path: Path, *, tcp: Optional[bool] = None) -> None:
        bridge = self
        tcp = os.name == "nt" if tcp is None else tcp
        token = secrets.token_hex(32) if tcp else None

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                deadline = time.monotonic() + CONTROL_READ_SECONDS
                try:
                    with io.BufferedReader(DeadlineReader(self.request, deadline, time.monotonic)) as stream:
                        line = stream.readline(MAX_CONTROL_LINE_BYTES + 1)
                    if not line.endswith(b"\n") or len(line) > MAX_CONTROL_LINE_BYTES:
                        raise ValueError("invalid control request length")
                    request = json.loads(line)
                    if not isinstance(request, dict):
                        raise ValueError("control request must be an object")
                    supplied = request.pop("token", "")
                    if tcp and (not isinstance(supplied, str) or not supplied.isascii()
                                or not hmac.compare_digest(supplied, token)):
                        reply = {"ok": False, "error": "invalid control token"}
                    else:
                        reply = bridge.control_command(request)
                except Exception as exc:
                    reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                self.request.settimeout(CONTROL_READ_SECONDS)
                self.wfile.write((json.dumps(reply) + "\n").encode("utf-8"))

        path.parent.mkdir(parents=True, exist_ok=True)
        if tcp:
            class Server(BoundedControlHandlers, socketserver.ThreadingTCPServer):
                pass
            server = Server(("127.0.0.1", 0), Handler)
            path = path.parent / "bridge.port"
        else:
            path.unlink(missing_ok=True)
            class UnixServer(BoundedControlHandlers, socketserver.ThreadingUnixStreamServer):
                pass
            server = UnixServer(str(path), Handler)
        try:
            if tcp:
                # Publish port last; the launcher holds the instance lock.
                (path.parent / "bridge.token").write_text(token, encoding="ascii")
                path.write_text(str(server.server_address[1]), encoding="ascii")
            server.daemon_threads = True
            self.control_tcp = tcp
            self.control = (server, path)
            threading.Thread(target=server.serve_forever, name="nspire-control", daemon=True).start()
        except BaseException:
            server.server_close()
            raise

    def _queue_backend_reset(self):
        reset = getattr(self.backend, "reset", None)
        with self.request_lock:
            if reset is not None and not self._reset_pending and not self._closing.is_set():
                self._reset_pending = True
                self.executor.submit(self._reset_backend, reset)

    def _reset_backend(self, reset) -> None:
        # Run after earlier answers, without blocking the USB receive loop.
        with self.request_lock:
            self._reset_pending = False
        with self.backend_lock:
            if not self._closing.is_set():
                reset()

    def _answer(self, key: tuple[int, int], payload: bytes) -> None:
        conversation_id, request_id = key
        if not self._request_live(key):
            self._finish_request(key)
            return
        try:
            effort, prompt = split_think_prefix(payload.decode("utf-8"))
            with self.backend_lock:
                if effort is not None and getattr(self.backend, "supports_effort", False):
                    text = self.backend.answer(prompt, effort=effort)
                else:
                    text = self.backend.answer(prompt)
                answer = text.encode("utf-8", errors="replace")
        except Exception as exc:
            opcode = OP_ERROR
            answer = f"{type(exc).__name__}: {exc}".encode()
        else:
            opcode = OP_RESPONSE
        if len(answer) > MAX_RESPONSE_BYTES:
            opcode = OP_ERROR
            answer = b"Response exceeds 16384 bytes; ask for a shorter answer."
        try:
            if self._request_live(key):
                self.send_message(opcode, request_id, conversation_id, answer)
            self.processed.add(key)
        finally:
            self._finish_request(key)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Persistent Ndless NavNet AI bridge")
    parser.add_argument("--helper", default=os.environ.get("NSPIRE_USB_HELPER", "java"))
    parser.add_argument("--backend", choices=("echo", "openai", "chatgpt"), default="echo")
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", DEFAULT_OPENAI_MODEL))
    parser.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL"))
    parser.add_argument("--api-timeout", type=float, default=float(os.environ.get("OPENAI_TIMEOUT_SECONDS", "180")))
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None, *, api_key: Optional[str] = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    from .hostlock import InstanceLock, USB_BUSY, UsbMutex
    home = default_home()
    try:
        lock = InstanceLock(home / "bridge.lock")
    except BlockingIOError:
        print(USB_BUSY, file=sys.stderr)
        return 75
    try:
        try:
            usb = UsbMutex()
        except BlockingIOError:
            print(USB_BUSY, file=sys.stderr)
            return 75
        with usb:
            return _run_locked(args, home, api_key)
    finally:
        lock.close()


def _run_locked(args, home: Path, api_key: Optional[str]) -> int:
    bridge = None
    previous = {}
    try:
        if os.name == "nt":
            from .winhost import require_student_closed
            require_student_closed()
        bridge = NavNetBridge(args.helper, args.backend, args.model, args.base_url, args.api_timeout,
                              api_key=api_key)
        threading.Thread(target=bridge._page_host, name="nspire-warmup", daemon=True).start()
        bridge.start_control(home / "bridge.sock")
        def stop(_signum, _frame):
            # Avoid blocking a signal handler inside an interrupted send lock.
            threading.Thread(target=bridge.stop, daemon=True).start()
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is not None:
                previous[signum] = signal.signal(signum, stop)
        return bridge.run()
    finally:
        try:
            if bridge is not None:
                bridge.close()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(main())
