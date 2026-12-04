from __future__ import annotations

import io
import os
from pathlib import Path
import re
import runpy
import sys
import threading
import time
import unittest
from contextlib import nullcontext, redirect_stderr
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge import localfiles, model_limits, protocol, render, webtools
from bridge.bridge import OpenAIBackend, read_env_file
from bridge.chatgpt_auth import ChatGPTError
from bridge.chatgpt_backend import ChatGPTPlanBackend, sse_events, sse_lines
from bridge.deadlines import DeadlineReader
from bridge.navnet_bridge import BoundedControlHandlers, NavNetBridge, page_diagnostics
from bridge.test_bridge import FakeCall, FakeMessage, FakeTools, chat_backend
from bridge.test_chatgpt import FakeHTTP, completed, credentials
from bridge.test_navnet_bridge import make_bridge

ANSWER_DELIVERY_MARGIN_SECONDS = 10


class RendererLimitsTests(unittest.TestCase):
    def test_heading_with_long_internal_space_run_renders_in_linear_time(self):
        cfg = render.RenderConfig(max_height=300)
        render.render_markdown("# Warm up", cfg)
        start = time.perf_counter()
        image = render.render_markdown("# Start" + " " * 50_000 + "end ###", cfg)
        self.assertLess(time.perf_counter() - start, 0.75)
        self.assertGreater(image.height, 1)

    def test_malformed_markup_and_ragged_table_finish_with_bounded_images(self):
        cfg = render.RenderConfig(max_height=300)
        render.render_markdown("warm up", cfg)
        inputs = (
            "[" * render.MAX_MARKDOWN_CHARS + "](still open",
            "~" * (render.MAX_MARKDOWN_CHARS - 2) + "`x",
            "| Key | Value |\n|---|---|\n" + "|a|b|\n" * 4000 + "|" + "|x" * 12000,
        )
        for text in inputs:
            with self.subTest(prefix=text[:20]):
                start = time.perf_counter()
                image = render.render_markdown(text, cfg)
                self.assertLess(time.perf_counter() - start, 2.0)
                self.assertEqual(image.width, cfg.width)
                self.assertGreater(image.height, 1)
                self.assertLessEqual(image.height, cfg.max_height)

    def test_markdown_character_cut_uses_truncation_note(self):
        with patch.object(render, "MAX_MARKDOWN_CHARS", 5), \
                patch.object(render._Layout, "blocks", autospec=True) as blocks:
            render.render_markdown("hello hidden text")
        self.assertEqual([block.text for block in blocks.call_args.args[1]],
                         ["hello", render.TRUNCATED_NOTE])


class ModelLimitsTests(unittest.TestCase):
    def test_answer_deadline_leaves_time_for_rendering_and_transfer(self):
        page_source = Path(__file__).resolve().parents[1] / "src" / "page" / "page.c"
        timeout = re.search(r"(?m)^#define\s+ANSWER_TIMEOUT_SECONDS\s+(\d+)\b",
                            page_source.read_text(encoding="utf-8"))
        self.assertIsNotNone(timeout)
        self.assertLess(model_limits.MAX_ANSWER_SECONDS + ANSWER_DELIVERY_MARGIN_SECONDS,
                        int(timeout.group(1)))

    def test_sse_limits_unterminated_lines_and_multiline_events(self):
        with patch("bridge.chatgpt_backend.MAX_SSE_EVENT_BYTES", 15):
            for events in (sse_events(sse_lines([b"data: ", b"x" * 12])),
                           sse_events([b"data: 123", b": comment", b""])):
                with self.assertRaisesRegex(ChatGPTError, "event was too large"):
                    list(events)
        self.assertEqual(list(sse_events(sse_lines([b'data: {"x":', b' 1}\r', b'\n\r\n']))), [{"x": 1}])

    def test_plan_and_api_key_stop_on_accumulated_text_limit(self):
        http = FakeHTTP(streams=[completed("12345")])
        plan = ChatGPTPlanBackend(auth=Mock(credentials=Mock(return_value=credentials())), http=http)
        api = OpenAIBackend.__new__(OpenAIBackend)
        api.model = "fake"
        api.messages = []
        api._answer_lock = threading.Lock()
        api.client = Mock()
        response = Mock()
        response.iter_bytes.return_value = iter([
            b'data: {"type":"response.output_text.delta","delta":"123"}\n\n',
            b'data: {"type":"response.output_text.delta","delta":"45"}\n\n',
        ])
        api.client.responses.with_streaming_response.create.return_value = nullcontext(response)
        with patch.object(model_limits, "MAX_ANSWER_CHARS", 4):
            for backend in (plan, api):
                with self.assertRaisesRegex(ChatGPTError, "^ChatGPT answer was too long$"):
                    backend.answer("question")
                self.assertEqual(backend.messages, [])

    def test_excess_and_oversized_tool_calls_get_error_outputs(self):
        backend, completions = chat_backend([FakeMessage("", [
            FakeCall("good", "web_search", "{}"), FakeCall("large", "web_search", "個" * 4),
            FakeCall("extra", "web_search", "{}"),
        ]), FakeMessage("done")])
        tools = FakeTools()
        with patch.object(webtools, "MAX_TOOL_ARGUMENT_BYTES", 8), \
                patch.object(webtools, "MAX_TOOL_CALLS_PER_ROUND", 2):
            self.assertEqual(backend.complete([], tools=tools), "done")
        self.assertEqual(tools.calls, [("web_search", "{}")])
        turn, good, large, extra = completions.requests[1]["messages"]
        self.assertEqual(turn["tool_calls"][1]["function"]["arguments"], "{}")
        self.assertEqual([good["content"], large["content"], extra["content"]],
                         ["result 1", "error: tool arguments are too large", "error: too many tool calls"])

    def test_answer_deadline_includes_tools_and_prevents_another_round(self):
        now = [0]
        backend, completions = chat_backend([FakeMessage("", [FakeCall("first", "web_search", "{}")])])
        backend.clock = lambda: now[0]
        tools = Mock(call=Mock(side_effect=lambda *_: now.__setitem__(0, model_limits.MAX_ANSWER_SECONDS)))
        with self.assertRaisesRegex(ChatGPTError, "answer timed out"):
            backend.complete([], tools=tools)
        self.assertEqual(len(completions.requests), 1)


class TransportLimitsTests(unittest.TestCase):
    def test_fetch_redirects_share_dns_and_http_time(self):
        now = [0]
        timeouts = []

        def resolve(*_):
            now[0] += 2
            return ["8.8.8.8"]

        def open_url(_url, _ip, seconds):
            timeouts.append(seconds)
            now[0] += 2
            return 302, {"location": "https://next.example/path"}, b""

        tools = webtools.WebTools(timeout=7, resolver=resolve, opener=open_url, clock=lambda: now[0])
        with self.assertRaisesRegex(webtools.WebError, "too long"):
            tools.fetch("https://start.example/")
        self.assertEqual(timeouts, [5, 1])

    def test_busy_dns_pool_refuses_without_creating_threads(self):
        full = Mock(acquire=Mock(return_value=False))
        with patch.object(webtools, "_DNS_SLOTS", full), patch("bridge.deadlines.threading.Thread") as thread:
            with self.assertRaises(webtools.WebError):
                webtools._with_timeout(Mock(), 5, "lookup")
        thread.assert_not_called()

    def test_socket_total_deadline_applies_across_slow_header_reads(self):
        now = [0]
        sock = Mock()

        def drip(buffer):
            buffer[0] = ord("a")
            now[0] += 2
            return 1

        sock.makefile.return_value.readinto.side_effect = drip
        with io.BufferedReader(DeadlineReader(sock, 5, lambda: now[0])) as stream:
            with self.assertRaises(TimeoutError):
                stream.readline()
        self.assertEqual([call.args[0] for call in sock.settimeout.call_args_list], [5, 3, 1])

    def test_control_concurrency_and_invalid_parameters(self):
        class Server:
            process_request = Mock()
            shutdown_request = Mock()

        class Bounded(BoundedControlHandlers, Server):
            pass

        server = Bounded()
        for _ in range(4):
            server.process_request("socket", "address")
        server.process_request("extra", "address")
        self.assertEqual(Server.process_request.call_count, 4)
        server.shutdown_request.assert_called_once_with("extra")
        bridge, _, _ = make_bridge()
        bridge.inject = Mock()
        bridge.dump_screen = Mock()
        for request in ({"cmd": "inject", "data": []}, {"cmd": "inject", "data": "漢"},
                        {"cmd": "block", "height": True}, {"cmd": "block", "height": 3001},
                        {"cmd": "dump", "path": str(Path.cwd() / "test.png"), "timeout": float("nan")}):
            self.assertFalse(bridge.control_command(request)["ok"])
        bridge.inject.assert_not_called()
        bridge.dump_screen.assert_not_called()

    def test_fragments_positive_limits_expiry_and_recent_request_ids(self):
        now = [0]
        reassembler = protocol.FragmentReassembler(protocol.PAGE_PAYLOAD_LIMITS, lambda: now[0])
        frames = list(protocol.fragment(protocol.OP_PREVIEW_REQ, 1, 1, b"x" * 400))
        first, second = [protocol.decode(frame)[-1] for frame in frames]
        for request_id in range(protocol.MAX_PARTIAL_MESSAGES + 1):
            reassembler.add(1, request_id, first)
        self.assertEqual(len(reassembler._buffers), protocol.MAX_PARTIAL_MESSAGES)
        with self.assertRaisesRegex(ValueError, "without start"):
            reassembler.add(1, 0, second)
        now[0] = protocol.PARTIAL_MESSAGE_SECONDS
        with self.assertRaisesRegex(ValueError, "without start"):
            reassembler.add(1, 1, second)
        oversized = protocol.FRAGMENT_HEADER.pack(
            protocol.OP_IME_REQ, 0, protocol.PAGE_PAYLOAD_LIMITS[protocol.OP_IME_REQ] + 1, 0) + b"a"
        with self.assertRaisesRegex(ValueError, "invalid fragment"):
            reassembler.add(1, 1, oversized)
        bridge, _, _ = make_bridge()
        bridge.handle(protocol.OP_REQUEST, 1, 1, b"x" * (protocol.PAGE_REQUEST_BYTES + 1))
        self.assertFalse(bridge.in_flight)
        with patch("bridge.navnet_bridge.MAX_RECENT_REQUEST_IDS", 2):
            for request_id in range(3):
                bridge.handle(protocol.OP_CANCEL, request_id, 1, b"")
        self.assertNotIn((1, 0), bridge.canceled)
        self.assertIn((1, 2), bridge.canceled)

    def test_helper_gets_ti_java_and_os_environment_without_model_credentials(self):
        bridge = NavNetBridge.__new__(NavNetBridge)
        bridge.command, bridge.cwd = ["fake-java"], None
        env = {"PATH": "java-path", "SystemRoot": "windows", "TEMP": "tmp", "JAVA_HOME": "jdk",
               "NSPIRE_CLIENT_SERVICE_ID": "0x5001", "OPENAI_API_KEY": "key",
               "OpenAI_Organization": "org", "NSPIREAI_SECRET": "secret", "CHATGPT_TOKEN": "token"}
        with patch.dict(os.environ, env, clear=True), patch("bridge.navnet_bridge.subprocess.Popen") as popen:
            bridge._spawn_helper()
        self.assertEqual(popen.call_args.kwargs["env"], {k: env[k] for k in list(env)[:5]}
                         if os.name != "nt" else {k.upper(): env[k] for k in list(env)[:5]})

    def test_page_diagnostics_drop_unknown_values_and_free_text(self):
        from bridge.navnet_bridge import HEARTBEAT_FIELDS, HELLO_FIELDS
        self.assertEqual(page_diagnostics(b"v=2;sid=123;private text;w=320secret;h=12345678901",
                                          HELLO_FIELDS, ";"), "v=2;sid=123")
        self.assertEqual(page_diagnostics(b"PONG b=4 s=3 u=private stall=2 free text",
                                          HEARTBEAT_FIELDS, " "), "b=4 s=3 stall=2")


class LocalFilesAndReleaseTests(unittest.TestCase):
    def test_bounded_read_and_warning_once_for_damaged_web_settings(self):
        path = Mock()
        handle = Mock()
        path.open.return_value = nullcontext(handle)
        handle.read.return_value = b"12345"
        with self.assertRaisesRegex(ValueError, "byte limit"):
            localfiles.read_bytes(path, 4)
        handle.read.assert_called_once_with(5)
        log = Mock()
        path = Path("damaged-round2-settings")
        with patch.object(localfiles, "read_bytes", side_effect=[b"[" * 2000, b"[]"]):
            self.assertEqual(localfiles.read_web_settings(path, log), {"web": False})
            self.assertEqual(localfiles.read_web_settings(path, log), {"web": False})
        log.warning.assert_called_once()

    def test_env_drops_invalid_values_and_keeps_good_settings(self):
        data = b'A="hello\x00world"\nB=valid\nNSPIREAI_EXTRA_PROMPT="\\ud800"\nC=\xff\n'
        with patch("bridge.bridge.read_bytes", return_value=data), self.assertLogs("bridge.bridge"):
            self.assertEqual(read_env_file(Path("invalid-round2-env")), {"B": "valid"})
        launcher = runpy.run_path("scripts/win/run_bridge.py")
        with patch.dict(os.environ, clear=True), redirect_stderr(io.StringIO()) as stderr:
            launcher["apply_env"]({"BAD": "\x00", "GOOD": "valid"})
            self.assertEqual(os.environ["GOOD"], "valid")
            self.assertIn("BAD", stderr.getvalue())

    def test_release_lock_bundle_and_peeled_public_tag(self):
        build = runpy.run_path("scripts/win/build-app.py")
        with patch.object(Path, "read_text", return_value="pinned==1.2\n"), \
                patch.object(build["metadata"], "version", return_value="1.3"):
            with self.assertRaisesRegex(SystemExit, "pinned is 1.3"):
                build["check_lock_versions"](Path("lock"))
            with redirect_stderr(io.StringIO()) as stderr:
                build["check_lock_versions"](Path("lock"), dev=True)
            self.assertIn("WARNING", stderr.getvalue())
        with patch.object(Path, "is_file", return_value=True):
            self.assertEqual([path.name for path in build["bundle_files"](Path("qml"), ("Main.qml",))],
                             ["Main.qml"])
        tags = "tag-object\trefs/tags/v2.1\ncommit\trefs/tags/v2.1^{}\n"
        with patch.object(build["subprocess"], "check_output", return_value=tags) as git, \
                redirect_stderr(io.StringIO()) as stderr:
            build["verify_public_tag"]("2.1", "commit")
            self.assertEqual(stderr.getvalue(), "")
            with self.assertRaisesRegex(SystemExit, "must point to build commit different"):
                build["verify_public_tag"]("2.1", "different")
            build["verify_public_tag"]("2.1", "different", allow_unpublished_tag=True)
            self.assertIn("must point to build commit different", stderr.getvalue())
        self.assertEqual(git.call_args.args[0][-2:], ["refs/tags/v2.1", "refs/tags/v2.1^{}"])
