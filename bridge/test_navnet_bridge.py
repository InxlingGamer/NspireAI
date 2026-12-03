from __future__ import annotations

# unittest discover -s bridge adds bridge/ ahead of the repository.
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import io
import subprocess
import time
import unittest
import threading
from unittest.mock import Mock, patch

from bridge.navnet_bridge import (
    NavNetBridge,
    OP_CANCEL,
    OP_NEW,
    OP_PING,
    OP_PONG,
    OP_REQUEST,
    OP_RESPONSE,
    OP_ERROR,
    OP_FRAGMENT,
    MAX_RESPONSE_BYTES,
    PAGE_FRESH_SECONDS,
    OP_BYE,
    OP_HELLO,
    MAX_PENDING_MENU_ACTIONS,
    RecentRequestIds,
)
from bridge.protocol import decode, encode
from bridge.protocol import FragmentReassembler, PAGE_PAYLOAD_LIMITS, fragment


class RecordingBackend:
    def __init__(self):
        self.prompts: list[str] = []
        self.reset_count = 0

    def answer(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return f"AI: {prompt}"

    def reset(self) -> None:
        self.reset_count += 1


def make_bridge() -> tuple[NavNetBridge, RecordingBackend, list[bytes]]:
    bridge = NavNetBridge.__new__(NavNetBridge)
    backend = RecordingBackend()
    sent: list[bytes] = []
    bridge.backend = backend
    bridge._closing = threading.Event()
    bridge._reset_pending = False
    bridge.processed = RecentRequestIds()
    bridge.canceled = RecentRequestIds()
    bridge.in_flight = set()
    bridge.active_cancellations = set()
    bridge.request_lock = threading.Lock()
    bridge.page_epoch = None
    bridge.latest_input = {}
    bridge.input_lock = threading.Lock()
    bridge.ui_slots = threading.BoundedSemaphore(MAX_PENDING_MENU_ACTIONS)
    bridge.fragments = FragmentReassembler(PAGE_PAYLOAD_LIMITS)
    bridge.conversation_id = None
    bridge.page_conversation = None
    bridge.page_lifecycle = "none"
    bridge.last_rx_at = None
    bridge.telemetry = ""
    bridge.telemetry_at = 0.0
    bridge.page_host = None
    bridge.page_host_error = None
    bridge.send = sent.append  # type: ignore[method-assign]
    return bridge, backend, sent


class DumpPathTests(unittest.TestCase):
    def test_page_failure_logs_omit_request_and_response_contents(self):
        bridge, _, _ = make_bridge()
        bridge.backend_lock = threading.Lock()
        bridge.in_flight = {(1, 2)}
        bridge.conversation_id = 1
        bridge.send_message = Mock()
        host = Mock()
        host.on_request.side_effect = ValueError("private question and answer")
        bridge.page_host = host
        host.on_preview.side_effect = ValueError("private preview")
        with patch.object(bridge, "_page_host", return_value=host), \
                patch("sys.stderr", new_callable=io.StringIO) as output:
            bridge._page_request((1, 2), b"question", object(), bridge.page_epoch)
            bridge._page_call("on_preview", 1, b"question")
        self.assertNotIn("private", output.getvalue())
        self.assertIn("ValueError", output.getvalue())

    def test_dump_requires_absolute_png_before_capture(self):
        bridge, _, _ = make_bridge()
        bridge.dump_screen = Mock(return_value=b"png")
        for path in (None, 4, "relative.png", str(Path.cwd() / "file.txt"), ""):
            reply = bridge.control_command({"cmd": "dump", "path": path})
            self.assertFalse(reply["ok"])
            self.assertIn("absolute .png", reply["error"])
        bridge.dump_screen.assert_not_called()
        target = Path.cwd() / "var/phase5/screen.PNG"
        with patch.object(Path, "write_bytes") as write:
            self.assertEqual(bridge.control_command({"cmd": "dump", "path": str(target)}),
                             {"ok": True, "bytes": 3})
        write.assert_called_once_with(b"png")


class NavNetBridgeTests(unittest.TestCase):
    def test_backend_startup_failure_does_not_open_usb_helper(self):
        with patch("bridge.navnet_bridge.make_backend", side_effect=RuntimeError("missing API key")):
            with patch("bridge.navnet_bridge.subprocess.Popen") as popen:
                with self.assertRaisesRegex(RuntimeError, "missing API key"):
                    NavNetBridge("helper", "openai", "model", None, 1.0)
                popen.assert_not_called()

    def test_session_ping_fragmented_request_response_new_and_cancel(self):
        """Exercise the ordered host-side session without a USB device.

        This is deliberately a wire-level test: the request is delivered as
        NavNet fragments, while the response is collected from the bridge's
        outgoing frames and reassembled exactly as the calculator does.
        """
        bridge, backend, sent = make_bridge()
        bridge.fragments = FragmentReassembler()

        bridge.handle(OP_PING, 1, 7, b"PING")
        self.assertEqual(decode(sent.pop(0)), (OP_PONG, 1, 7, b"PONG"))

        prompt = ("fragmented-" + "问" * 180).encode("utf-8")
        frames = list(fragment(OP_REQUEST, 2, 7, prompt))
        request_reassembly = FragmentReassembler()
        for frame in frames:
            opcode, request_id, conversation_id, payload = decode(frame)
            self.assertEqual(opcode, 8)
            complete = request_reassembly.add(conversation_id, request_id, payload)
            # The bridge receives the same fragments above; this local
            # reassembly only verifies the generated request sequence.
            bridge.handle_frame(frame)
            if complete is not None:
                self.assertEqual(complete, (OP_REQUEST, prompt))

        bridge.executor.shutdown(wait=True)
        out = [decode(frame) for frame in sent]
        response = FragmentReassembler()
        complete_response = None
        for opcode, request_id, conversation_id, payload in out:
            self.assertEqual((request_id, conversation_id), (2, 7))
            if opcode == OP_FRAGMENT:
                complete_response = response.add(conversation_id, request_id, payload)
            else:
                complete_response = (opcode, payload)
        self.assertEqual(complete_response, (OP_RESPONSE, b"AI: " + prompt))
        self.assertEqual(backend.prompts, [prompt.decode("utf-8")])

        # A new conversation invalidates the old namespace; a canceled request
        # must not reach the backend or produce a late response.
        sent.clear()
        bridge.executor = __import__("concurrent.futures", fromlist=["ThreadPoolExecutor"]).ThreadPoolExecutor(max_workers=1)
        bridge.handle(OP_NEW, 0, 8, b"")
        bridge.handle(OP_CANCEL, 3, 8, b"")
        bridge.handle(OP_REQUEST, 3, 8, b"canceled")
        bridge.executor.shutdown(wait=True)
        self.assertEqual(bridge.conversation_id, 8)
        self.assertEqual(backend.prompts, [prompt.decode("utf-8")])
        self.assertEqual(sent, [])

    def test_response_byte_limit(self):
        for answer, expected in [
            ("x" * MAX_RESPONSE_BYTES, OP_RESPONSE),
            ("x" * (MAX_RESPONSE_BYTES + 1), OP_ERROR),
            ("\u4f60" * 6000, OP_ERROR),
            ("x" * 70000, OP_ERROR),
        ]:
            with self.subTest(size=len(answer.encode())):
                bridge, backend, sent = make_bridge()
                backend.answer = lambda prompt: answer
                bridge.handle(OP_REQUEST, 1, 1, b"test")
                bridge.executor.shutdown(wait=True)
                reassembler = FragmentReassembler()
                result = None
                for frame in sent:
                    opcode, rid, cid, payload = decode(frame)
                    self.assertEqual((rid, cid), (1, 1))
                    result = reassembler.add(cid, rid, payload) if opcode == 8 else (opcode, payload)
                self.assertIsNotNone(result)
                self.assertEqual(result[0], expected)
                self.assertLessEqual(len(result[1]), MAX_RESPONSE_BYTES)
                if expected == OP_RESPONSE:
                    self.assertEqual(result[1], answer.encode())

    def test_ping_gets_pong_with_same_ids(self):
        bridge, _, sent = make_bridge()
        bridge.handle(OP_PING, 7, 3, b"PING")
        self.assertEqual(decode(sent[0]), (OP_PONG, 7, 3, b"PONG"))

    def test_request_is_answered_and_deduplicated(self):
        bridge, backend, sent = make_bridge()
        bridge.handle(OP_REQUEST, 11, 2, "你好".encode())
        bridge.handle(OP_REQUEST, 11, 2, "你好".encode())
        bridge.executor.shutdown(wait=True)
        self.assertEqual(backend.prompts, ["你好"])
        self.assertEqual(decode(sent[0]), (OP_RESPONSE, 11, 2, "AI: 你好".encode()))

    def test_cancel_prevents_late_request(self):
        bridge, backend, sent = make_bridge()
        bridge.handle(OP_CANCEL, 4, 1, b"")
        bridge.handle(OP_REQUEST, 4, 1, b"ignored")
        self.assertEqual(backend.prompts, [])
        self.assertEqual(sent, [])

    def test_new_conversation_resets_backend(self):
        bridge, backend, _ = make_bridge()
        bridge.handle(OP_NEW, 0, 9, b"")
        bridge.executor.shutdown(wait=True)
        self.assertEqual(backend.reset_count, 1)
        self.assertEqual(bridge.conversation_id, 9)

    def test_large_response_is_fragmented(self):
        bridge, backend, sent = make_bridge()
        backend.answer = lambda prompt: "x" * 5000
        bridge.handle(OP_REQUEST, 12, 4, b"long")
        bridge.executor.shutdown(wait=True)
        self.assertGreater(len(sent), 1)
        reassembler = FragmentReassembler()
        complete = None
        for frame in sent:
            opcode, request_id, conversation_id, payload = decode(frame)
            self.assertEqual((opcode, request_id, conversation_id), (8, 12, 4))
            complete = reassembler.add(conversation_id, request_id, payload)
        self.assertEqual(complete, (OP_RESPONSE, b"x" * 5000))

    def test_new_chat_during_slow_answer_does_not_block_ping(self):
        bridge, backend, sent = make_bridge()
        started, release, handled = threading.Event(), threading.Event(), threading.Event()

        def answer(prompt):
            if prompt == "old":
                started.set()
                release.wait(3)
            return "AI: " + prompt

        backend.answer = answer
        bridge.handle(OP_REQUEST, 1, 1, b"old")
        self.assertTrue(started.wait(1))

        def receive():
            bridge.handle(OP_NEW, 0, 2, b"")
            bridge.handle(OP_PING, 2, 2, b"PING")
            bridge.handle(OP_REQUEST, 3, 2, b"new")
            handled.set()

        receiver = threading.Thread(target=receive)
        receiver.start()
        try:
            self.assertTrue(handled.wait(1), "USB receiver blocked on model answer")
            self.assertEqual(decode(sent[0]), (OP_PONG, 2, 2, b"PONG"))
        finally:
            release.set()
            receiver.join(4)
            bridge.executor.shutdown(wait=True)
        self.assertEqual([decode(f) for f in sent], [
            (OP_PONG, 2, 2, b"PONG"),
            (OP_RESPONSE, 3, 2, b"AI: new"),
        ])
        self.assertEqual(backend.reset_count, 2)


class PageDispatchTests(unittest.TestCase):
    """Suggestion requests go to the page host, the newest letters first."""

    class Host:
        def __init__(self):
            self.calls: list[tuple] = []

        def on_ime(self, request_id, payload):
            self.calls.append(("ime", request_id, payload))

    class Inline:
        """An executor that runs the work when the test says so."""

        def __init__(self):
            self.queued: list[tuple] = []

        def submit(self, function, *args):
            self.queued.append((function, args))

        def run(self):
            while self.queued:
                function, args = self.queued.pop(0)
                function(*args)

    def test_superseded_requests_are_dropped(self):
        from bridge.navnet_bridge import OP_IME_REQ, OP_PREVIEW_REQ
        from bridge.protocol import OP_IME_PICK

        bridge, _backend, _sent = make_bridge()
        host = self.Host()
        bridge.page_host = host
        bridge.page_host_error = None
        bridge.page_host_lock = threading.Lock()
        bridge.ui_executor = self.Inline()
        bridge.handle(OP_IME_REQ, 1, 7, b"\x80mo")
        bridge.handle(OP_IME_PICK, 1, 7, b"old page")   # ignored
        host.on_preview = Mock()
        for request_id in range(2, 200):
            bridge.handle(OP_IME_REQ, request_id, 7, b"\x80mod")
            bridge.handle(OP_PREVIEW_REQ, request_id, 7, str(request_id).encode())
        self.assertEqual(len(bridge.ui_executor.queued), 2)
        bridge.ui_executor.run()
        self.assertEqual(host.calls, [("ime", 199, b"\x80mod")])
        host.on_preview.assert_called_once_with(199, b"199")


class PageCloseTests(unittest.TestCase):
    def test_bye_makes_the_helper_go_quiet(self):
        from bridge.navnet_bridge import OP_BYE, PAGE_CLOSE_QUIET_MS

        bridge, _backend, _sent = make_bridge()
        commands: list[str] = []
        bridge.helper_command = commands.append
        bridge.page_conversation = 7
        bridge.handle(OP_BYE, 0, 7, b"BYE")
        self.assertEqual(commands, [f"IDLE {PAGE_CLOSE_QUIET_MS}"])
        self.assertIsNone(bridge.page_conversation)


class PageStateTests(unittest.TestCase):
    def setUp(self):
        self.bridge, _, _ = make_bridge()
        self.bridge.fragments = FragmentReassembler()
        self.bridge.ui_executor = Mock()
        self.bridge.helper_command = Mock()
        self.addCleanup(lambda: getattr(self.bridge, "executor", Mock()).shutdown(wait=True))

    def receive(self, opcode, now, payload=b""):
        with patch("bridge.navnet_bridge.time.monotonic", return_value=now):
            self.bridge.handle_frame(encode(opcode, 1, 7, payload))

    def test_lifecycle_and_any_frame_refresh(self):
        self.assertEqual(self.bridge.page_state(0), "none")
        self.receive(OP_PONG, 0)
        self.assertEqual(self.bridge.page_state(0), "none")
        self.receive(OP_HELLO, 0)
        self.assertEqual(self.bridge.page_state(0), "open")
        self.assertEqual(self.bridge.page_state(PAGE_FRESH_SECONDS), "open")
        self.assertEqual(self.bridge.page_state(PAGE_FRESH_SECONDS + 0.1), "silent")
        self.receive(OP_PING, 10, b"PING")
        self.assertEqual(self.bridge.page_state(10), "open")
        self.receive(OP_BYE, 11, b"BYE")
        self.assertEqual(self.bridge.page_state(11), "closed")
        self.receive(OP_PONG, 12)
        self.assertEqual(self.bridge.page_state(12), "closed")
        self.receive(OP_HELLO, 13)
        self.assertEqual(self.bridge.page_state(13), "open")

    def test_incomplete_fragment_refreshes_silent_page(self):
        self.receive(OP_HELLO, 1)
        self.assertEqual(self.bridge.page_state(10), "silent")
        frame = next(iter(fragment(OP_REQUEST, 2, 7, b"x" * 900)))
        with patch("bridge.navnet_bridge.time.monotonic", return_value=10):
            self.bridge.handle_frame(frame)
        self.assertEqual(self.bridge.last_rx_at, 10)
        self.assertEqual(self.bridge.page_state(10), "open")

    def test_status_preserves_keys_and_reports_freshness(self):
        with patch("bridge.navnet_bridge.time.monotonic", return_value=0):
            status = self.bridge.control_command({"cmd": "status"})
        self.assertIsNone(status["last_rx_age"])
        self.assertEqual(status["page_state"], "none")
        self.receive(OP_HELLO, 0)
        for now, state in ((2, "open"), (7, "silent")):
            with self.subTest(state=state), patch("bridge.navnet_bridge.time.monotonic", return_value=now):
                self.assertEqual(self.bridge.control_command({"cmd": "status"}), {
                    "ok": True, "telemetry": "", "telemetry_age": None,
                    "page": state == "open", "page_state": state, "last_rx_age": now,
                    "page_host": False, "page_host_error": None,
                    "helper_restarts": 0, "helper_state": "running",
                    "chatgpt_usage_limit_at": None,
                    "backend": "", "calculator_connected": False,
                    "calculator_connected_age": None, "page_seen": False,
                })

    def test_status_tracks_node_and_latches_hello_until_disconnect(self):
        self.bridge._node_presence = (None, False)

        def node(line, now):
            with patch("bridge.navnet_bridge.time.monotonic", return_value=now):
                self.bridge._read_helper(Mock(stdout=io.StringIO(line)))
                status = self.bridge.control_command({"cmd": "status"})
                return status["calculator_connected"], status["page_seen"], status["calculator_connected_age"]

        self.receive(OP_HELLO, 0)
        self.assertEqual(node("NODE 1\n", 1), (True, False, 0))
        self.assertEqual(node("NODE 1\n", 61), (True, False, 60))
        self.receive(OP_HELLO, 62)
        self.receive(OP_BYE, 63)
        self.assertEqual(node("NODE 1\n", 70), (True, True, 69))
        self.assertEqual(node("NODE 0\n", 71), (False, False, None))
        self.assertEqual(node("NODE 1\n", 72), (True, False, 0))

    def test_status_reports_shared_backend_usage_limit(self):
        self.bridge.backend.usage_limit_at = 1700000000.5
        self.assertEqual(self.bridge.control_command({"cmd": "status"})["chatgpt_usage_limit_at"],
                         1700000000.5)
        self.bridge.backend.usage_limit_at = None
        self.assertIsNone(self.bridge.control_command({"cmd": "status"})["chatgpt_usage_limit_at"])

    def test_stop_refused_open_or_silent(self):
        self.receive(OP_HELLO, 1)
        for now, state in ((2, "open"), (8, "silent")):
            with self.subTest(state=state), patch("bridge.navnet_bridge.time.monotonic", return_value=now), patch("bridge.navnet_bridge.threading.Thread") as thread:
                reply = self.bridge.control_command({"cmd": "stop"})
                self.assertFalse(reply["ok"])
                self.assertIn(state, reply["error"])
                self.assertIn("Esc", reply["error"])
                thread.assert_not_called()

    def test_stop_allowed_none_closed_or_forced(self):
        for lifecycle, now, force in (("none", 1, False), ("closed", 1, False),
                                      ("open", 2, True), ("open", 8, True)):
            self.bridge.page_lifecycle = lifecycle
            self.bridge.last_rx_at = 1
            with self.subTest(lifecycle=lifecycle, now=now), patch("bridge.navnet_bridge.time.monotonic", return_value=now), patch("bridge.navnet_bridge.threading.Thread") as thread:
                reply = self.bridge.control_command({"cmd": "stop", "force": force})
                self.assertTrue(reply["ok"])
                thread.return_value.start.assert_called_once()


class KeepAwakeTests(unittest.TestCase):
    def test_awake_only_while_the_page_is_open_and_talking(self):
        bridge, _backend, _sent = make_bridge()
        self.assertFalse(bridge.wants_awake(now=100.0))         # never opened
        bridge.page_lifecycle = "open"
        bridge.last_rx_at = 100.0
        self.assertTrue(bridge.wants_awake(now=130.0))
        self.assertTrue(bridge.wants_awake(now=100.0 + 590))   # quiet but within the grace
        self.assertFalse(bridge.wants_awake(now=100.0 + 700))  # frozen or unplugged
        bridge.page_lifecycle = "closed"
        self.assertFalse(bridge.wants_awake(now=130.0))


class PageTelemetryTests(unittest.TestCase):
    def test_stall_pongs_log_immediately_and_preserve_payload(self):
        bridge, _, _ = make_bridge()
        bridge._closing = threading.Event()
        bridge.handle_frame = Mock()
        bridge.telemetry_logged = 100.0
        payloads = [b"PONG b=42 s=3 u=12", b"PONG b=42 s=3 u=12 stall=2",
                    b"PONG b=42 s=3 u=12 stall=3", b"PONG b=43 s=3 u=11",
                    b"PONG b=44 s=8 u=8"]
        process = Mock(stdout=io.StringIO("".join(
            "RX " + encode(OP_PONG, 1, 7, p).hex() + "\n" for p in payloads)))
        with patch("bridge.navnet_bridge.time.monotonic", side_effect=[101, 102, 103, 104, 113]), patch("builtins.print") as output:
            bridge._read_helper(process)
        self.assertEqual(output.call_args_list, [
            unittest.mock.call("page " + payloads[i].decode("ascii"), flush=True)
            for i in (1, 2, 4)])
        self.assertEqual(bridge.telemetry, payloads[-1].decode("ascii"))
        self.assertEqual(bridge.handle_frame.call_count, len(payloads))


class HelperRecoveryTests(unittest.TestCase):
    def test_close_discards_pending_answer_and_coalesced_reset_while_model_is_blocked(self):
        from bridge.navnet_bridge import main

        bridge = self.bridge()
        started, release, closed = threading.Event(), threading.Event(), threading.Event()

        def answer(prompt):
            started.set()
            release.wait()
            return "Canceled answer"

        bridge.backend.answer = Mock(side_effect=answer)
        bridge.backend.reset = Mock()
        bridge.send_message = Mock()
        bridge.handle(OP_REQUEST, 1, 1, b"running")
        try:
            self.assertTrue(started.wait(1))
            for conversation in range(2, 30):
                bridge.handle(OP_NEW, 0, conversation, b"")
            with patch.object(bridge.executor, "submit", wraps=bridge.executor.submit) as submit:
                bridge.handle(OP_REQUEST, 2, 29, b"queued")
                submit.assert_called_once()
            self.assertEqual(bridge.executor._queue.qsize(), 2)

            bridge.run = Mock(return_value=0)
            bridge.start_control = Mock()
            bridge._page_host = Mock()

            def stop():
                try:
                    main(["--helper", "fake"])
                finally:
                    closed.set()

            with patch("bridge.navnet_bridge.NavNetBridge", return_value=bridge), \
                    patch("bridge.navnet_bridge.signal.signal"), \
                    patch("bridge.navnet_bridge.default_home", return_value=Path("var/phase5")), \
                    patch("bridge.winhost.require_student_closed"), \
                    patch("bridge.hostlock.InstanceLock") as lock:
                closer = threading.Thread(target=stop, daemon=True)
                closer.start()
                self.assertTrue(closed.wait(1), "shutdown waited for the blocked model")
                lock.return_value.close.assert_called_once_with()
            self.assertFalse(bridge._request_live((1, 1)))
            self.assertIn((1, 1), bridge.active_cancellations)
            self.assertFalse(bridge.in_flight)
        finally:
            release.set()
            bridge.executor.shutdown(wait=True, cancel_futures=True)
        bridge.backend.answer.assert_called_once_with("running")
        bridge.backend.reset.assert_called_once_with()
        bridge.send_message.assert_not_called()

    def helper(self, pid):
        process = Mock(pid=pid, stdin=io.StringIO(), stdout=io.StringIO())
        process.wait.return_value = 0
        process.poll.return_value = 0
        return process

    def bridge(self):
        self.old, self.new = self.helper(100), self.helper(200)
        self.launch = patch("bridge.navnet_bridge.subprocess.Popen", return_value=self.old)
        self.popen = self.launch.start()
        self.addCleanup(self.launch.stop)
        bridge = NavNetBridge("fake", "echo", "", None, 1)
        self.addCleanup(bridge.close)
        bridge.restart_delays = (0.001, 0.002, 0.004, 0.006)
        self.popen.return_value = self.new
        return bridge

    def test_eof_restarts_and_reads_new_stdout(self):
        bridge = self.bridge()
        frame = encode(OP_PONG, 7, 1, b"PONG b=10 s=2 private text")
        self.new.stdout = io.StringIO("NODE 1\nRX " + frame.hex() + "\n")
        bridge.handle_frame = Mock(side_effect=lambda frame: bridge.stop())
        self.assertEqual(bridge.run(), 0)
        bridge.handle_frame.assert_called_once_with(frame)
        self.assertEqual(bridge.telemetry, "PONG b=10 s=2")
        self.assertEqual(bridge.helper_restarts, 1)
        self.assertTrue(self.old.stdin.closed)
        self.assertTrue(self.new.stdin.closed)
        self.assertEqual(self.popen.call_count, 2)

    def test_server_exit_cleanup_state_and_stale_notification(self):
        bridge = self.bridge()
        owner = bridge.server_owner = Mock()
        host = bridge.page_host = object()
        bridge.page_lifecycle = "open"
        bridge.last_rx_at = time.monotonic()
        bridge.page_conversation = 42
        fragments = bridge.fragments
        bridge._server_exited(self.old)
        self.assertTrue(self.old.stdin.closed)
        with patch("bridge.winhost.require_student_closed") as check:
            self.assertTrue(bridge._restart_helper(self.old))
        owner.cleanup.assert_called_once_with(100)
        check.assert_called_once()
        self.assertIs(bridge.page_host, host)
        self.assertIsNone(bridge.page_conversation)
        self.assertIsNot(bridge.fragments, fragments)
        self.assertEqual(bridge.page_lifecycle, "open")
        self.assertEqual(bridge.page_state(bridge.last_rx_at + 7), "silent")
        self.assertEqual(bridge.helper_state, "running")
        bridge._server_exited(self.old)
        self.assertFalse(self.new.stdin.closed)

    def test_backoff_sequence_and_both_resets(self):
        bridge = self.bridge()
        delays = []
        with patch.object(bridge._closing, "wait", side_effect=lambda delay: delays.append(delay) or False):
            for _ in range(6):
                self.popen.return_value = self.helper(300 + len(delays))
                bridge._restart_helper(bridge.process)
            self.assertEqual(delays, [0.001, 0.002, 0.004, 0.006, 0.006, 0.006])
            bridge._read_helper(Mock(stdout=io.StringIO("NODE 1\n")))
            bridge._restart_helper(bridge.process)
            self.assertEqual(delays[-1], 0.001)
            bridge._failures = 10
            bridge._started_at = time.monotonic() - 301
            bridge._restart_helper(bridge.process)
            self.assertEqual(delays[-1], 0.001)

    def test_student_and_launch_failures_keep_retrying(self):
        bridge = self.bridge()
        bridge.server_owner = Mock()
        self.popen.side_effect = [OSError("launch failed"), self.new]
        with patch("bridge.winhost.require_student_closed", side_effect=[RuntimeError("Student Software"), None, None]) as check:
            self.assertTrue(bridge._restart_helper(self.old))
        self.assertEqual(check.call_count, 3)
        self.assertEqual(bridge._failures, 3)
        self.assertEqual(bridge.helper_restarts, 1)

    def test_cleanup_failure_is_paced_and_retried_before_launch(self):
        bridge = self.bridge()
        bridge.server_owner = Mock()
        bridge.server_owner.cleanup.side_effect = [RuntimeError("cleanup failed"), None]
        with patch.object(bridge._closing, "wait", return_value=False) as wait, patch("bridge.winhost.require_student_closed"):
            self.assertTrue(bridge._restart_helper(self.old))
        self.assertEqual([c.args[0] for c in wait.call_args_list], [0.001, 0.002])
        self.assertEqual(bridge.server_owner.cleanup.call_count, 2)
        bridge.server_owner.cleanup.side_effect = None

    def test_stop_interrupts_backoff_and_never_spawns(self):
        bridge = self.bridge()
        bridge.restart_delays = (60,)
        waiting = threading.Event()
        real_wait = bridge._closing.wait
        def wait(delay):
            waiting.set()
            return real_wait(delay)
        with patch.object(bridge._closing, "wait", side_effect=wait):
            thread = threading.Thread(target=bridge._restart_helper, args=(self.old,))
            thread.start()
            self.assertTrue(waiting.wait(1))
            started = time.monotonic()
            bridge.stop()
            thread.join(1)
        self.assertLess(time.monotonic() - started, 1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.popen.call_count, 1)
        bridge._server_exited(self.old)
        self.assertFalse(bridge._restart_helper(self.old))

    def test_stop_during_student_check_prevents_launch(self):
        bridge = self.bridge()
        bridge.server_owner = Mock()
        with patch("bridge.winhost.require_student_closed", side_effect=bridge.close):
            self.assertFalse(bridge._restart_helper(self.old))
        self.assertEqual(self.popen.call_count, 1)

    def test_close_waits_for_launch_in_progress_and_reaps_new_helper(self):
        bridge = self.bridge()
        launching, release = threading.Event(), threading.Event()
        def spawn():
            launching.set()
            self.assertTrue(release.wait(2))
            return self.new
        with patch.object(bridge, "_spawn_helper", side_effect=spawn):
            restart = threading.Thread(target=bridge._restart_helper, args=(self.old,))
            restart.start()
            self.assertTrue(launching.wait(1))
            close = threading.Thread(target=bridge.close)
            close.start()
            self.assertTrue(bridge._closing.wait(1))
            release.set()
            restart.join(1)
            close.join(1)
        self.assertFalse(restart.is_alive())
        self.assertFalse(close.is_alive())
        self.assertTrue(self.new.stdin.closed)
        self.new.wait.assert_called()

    def test_gap_and_closed_pipe_do_not_break_answer_worker(self):
        bridge = self.bridge()
        bridge.helper_state = "restarting"
        self.assertEqual(bridge.control_command({"cmd": "status"})["helper_state"], "restarting")
        bridge.conversation_id = 1
        bridge.in_flight.add((1, 1))
        bridge.executor.submit(bridge._answer, (1, 1), b"hello").result(1)
        bridge.helper_command("IDLE 3000")
        self.assertNotIn((1, 1), bridge.in_flight)
        self.assertEqual(self.old.stdin.getvalue(), "")
        self.old.stdin.close()
        bridge.helper_state = "running"
        bridge.executor.submit(bridge._answer, (1, 2), b"again").result(1)
        status = bridge.control_command({"cmd": "status"})
        self.assertEqual(status["helper_restarts"], 0)
        self.assertEqual(status["helper_state"], "running")

    def test_shutdown_waits_for_watchdog_then_escalates(self):
        bridge = self.bridge()
        self.old.wait.side_effect = [subprocess.TimeoutExpired("fake", 10),
                                     subprocess.TimeoutExpired("fake", 3), 0]
        bridge._stop_helper(self.old)
        self.assertEqual([c.kwargs for c in self.old.wait.call_args_list],
                         [{"timeout": 10}, {"timeout": 3}, {}])
        self.old.terminate.assert_called_once()
        self.old.kill.assert_called_once()
        self.old.wait.side_effect = None

    def test_non_java_has_no_server_watcher(self):
        bridge = self.bridge()
        with patch("bridge.navnet_bridge.threading.Thread") as thread:
            bridge._watch_helper(self.old)
        thread.assert_not_called()


if __name__ == "__main__":
    unittest.main()
