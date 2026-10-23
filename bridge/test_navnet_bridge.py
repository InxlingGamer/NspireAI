from __future__ import annotations

# unittest discover -s bridge adds bridge/ ahead of the repository.
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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
)
from bridge.protocol import decode, encode
from bridge.protocol import FragmentReassembler, fragment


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
    bridge.processed = set()
    bridge.canceled = set()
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
    """Input method traffic goes to the page host, the newest letters first."""

    class Host:
        def __init__(self):
            self.calls: list[tuple] = []

        def on_ime(self, request_id, payload):
            self.calls.append(("ime", request_id, payload))

        def on_ime_pick(self, payload):
            self.calls.append(("pick", payload))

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
        from bridge.navnet_bridge import OP_IME_PICK, OP_IME_REQ

        bridge, _backend, _sent = make_bridge()
        host = self.Host()
        bridge.page_host = host
        bridge.page_host_error = None
        bridge.page_host_lock = threading.Lock()
        bridge.ui_executor = self.Inline()
        bridge.handle(OP_IME_REQ, 1, 7, b"\x00n")
        bridge.handle(OP_IME_PICK, 1, 7, "ni\t你\t".encode("utf-8"))
        bridge.handle(OP_IME_REQ, 2, 7, b"\x00ni")
        bridge.handle(OP_IME_REQ, 3, 7, b"\x00nih")
        bridge.ui_executor.run()
        self.assertEqual(host.calls, [("pick", "ni\t你\t".encode("utf-8")),
                                      ("ime", 3, b"\x00nih")])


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
        frame = next(iter(fragment(OP_REQUEST, 2, 7, b"x" * 5000)))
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
                })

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


if __name__ == "__main__":
    unittest.main()
