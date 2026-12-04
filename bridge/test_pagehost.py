from __future__ import annotations

# unittest discover -s bridge adds bridge/ ahead of the repository.
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import struct
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, Mock, patch

from bridge import imagecodec
from bridge.bridge import EchoBackend
from bridge.webtools import SearchResult, WebTools
from bridge.pagehost import (
    ACT_SEND,
    ACT_SEND_STAY,
    HELP_PAGES,
    MAX_USER_LABEL_CHARS,
    MENU_HEIGHT,
    MENU_WIDTH,
    PREVIEW_MAX_H,
    SCREEN_PACKS,
    SCREEN_ROOT,
    SYSTEM_PROMPT,
    DEFAULT_SYSTEM_PROMPT,
    effective_system_prompt,
    PageHost,
    ascii_label,
    auto_math,
    close_groups,
    parse_kv,
    parse_tags,
    png_from_rgb565_runs,
)
from bridge.protocol import (
    OP_BLOCK,
    OP_CLEAR,
    OP_ERROR,
    OP_IME,
    OP_PREVIEW,
    OP_RESPONSE,
    OP_SCREEN,
    OP_STATE,
    PAGE_REQUEST_BYTES,
)


class HelperTests(unittest.TestCase):
    def test_default_system_prompt_has_only_generic_instructions(self):
        self.assertEqual(DEFAULT_SYSTEM_PROMPT, (
            "You are answering on a TI-Nspire calculator with a tiny 320x240 screen. "
            "Be minimal but absolutely correct: no filler, no repetition. "
            "For math problems, show the work as short steps, then the final answer. "
            "Write math in LaTeX ($...$ inline, \\[...\\] on its own line) and keep each "
            "formula short enough for a narrow screen; no tables or wide layouts. "
            "If you are not sure of something, say so instead of guessing."
        ))

    def test_extra_instructions_follow_default_or_override(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(effective_system_prompt(), DEFAULT_SYSTEM_PROMPT)
            os.environ["NSPIREAI_EXTRA_PROMPT"] = "Use SI units.\nKeep labels."
            self.assertEqual(effective_system_prompt(),
                             DEFAULT_SYSTEM_PROMPT + "\n\nUse SI units.\nKeep labels.")
            os.environ["NSPIREAI_SYSTEM_PROMPT"] = " Custom instructions "
            self.assertEqual(effective_system_prompt(),
                             "Custom instructions\n\nUse SI units.\nKeep labels.")

    def test_disabled_prompt_suppresses_extra_and_blank_extra_is_ignored(self):
        with patch.dict(os.environ, {"NSPIREAI_EXTRA_PROMPT": "Extra"}, clear=True):
            for disabled in ("none", " NONE ", "off", "", "  "):
                os.environ["NSPIREAI_SYSTEM_PROMPT"] = disabled
                self.assertEqual(effective_system_prompt(), "")
            del os.environ["NSPIREAI_SYSTEM_PROMPT"]
            for blank in ("", " \n\t"):
                os.environ["NSPIREAI_EXTRA_PROMPT"] = blank
                self.assertEqual(effective_system_prompt(), DEFAULT_SYSTEM_PROMPT)

    def test_parse_tags(self):
        self.assertEqual(parse_tags("#think:high #cmd:solve x^2=4"),
                         ({"think": "high", "cmd": "solve"}, "x^2=4"))
        self.assertEqual(parse_tags("plain text"), ({}, "plain text"))
        # Only known tags are stripped; a hashtag in the question stays.
        self.assertEqual(parse_tags("#hello world"), ({}, "#hello world"))
        self.assertEqual(parse_tags("#think:off"), ({"think": "off"}, ""))
        # With the page's separator, the user's own text is never parsed.
        self.assertEqual(parse_tags("#think:low \x1f#cmd:not a tag"),
                         ({"think": "low"}, "#cmd:not a tag"))
        self.assertEqual(parse_tags("#think:high #cmd:solve \x1fx^2=4"),
                         ({"think": "high", "cmd": "solve"}, "x^2=4"))

    def test_parse_kv_and_label(self):
        self.assertEqual(parse_kv("v=2;w=320;n=0"), {"v": "2", "w": "320", "n": "0"})
        self.assertEqual(ascii_label("解方程 x^2", 16), "x^2")
        self.assertEqual(ascii_label("勾股定理", 16), "chat")
        self.assertEqual(ascii_label("a;b=c", 16), "ab=c")

    def test_auto_math(self):
        cases = {
            "solve x^2 + \\frac{1}{2} = 0 for x": "solve $x^2 + \\frac{1}{2} = 0$ for x",
            "what is 12*17": "what is $12*17$",
            "hello world": "hello world",
            "I have 3 apples": "I have 3 apples",
            "jie fang cheng x^2=4.": "jie fang cheng $x^2=4$.",
            "f(x) = 2x + 1, find f(3)": "$f(x) = 2x + 1$, find $f(3)$",
            "already $x^2$ here": "already $x^2$ here",
            # Chinese has no spaces: the formula is cut out of the sentence.
            "求x^2+1的导数": "求$x^2+1$的导数",
            "f(x)=2x+1，求f(3)": "$f(x)=2x+1$，求$f(3)$",
            "因式分解x^2-4。": "因式分解$x^2-4$。",
            "3个苹果": "3个苹果",
        }
        for text, expected in cases.items():
            self.assertEqual(auto_math(text), expected, text)

    def test_close_groups(self):
        self.assertEqual(close_groups("\\frac{1}{"), "\\frac{1}{\\cdots}")
        self.assertEqual(close_groups("x^"), "x")
        self.assertEqual(close_groups("\\sqrt{x+1"), "\\sqrt{x+1}")

    def test_dump_decoding(self):
        payload = struct.pack(">HHB", 2, 2, 1)
        payload += bytes([3, 0xF8, 0x00]) + bytes([1, 0x00, 0x1F])  # 3 red, 1 blue
        width, height, png = png_from_rgb565_runs(payload)
        self.assertEqual((width, height), (2, 2))
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        with self.assertRaises(ValueError):
            png_from_rgb565_runs(struct.pack(">HHB", 2, 2, 1) + bytes([3, 0, 0]))


class PageHostTests(unittest.TestCase):
    def test_api_key_backend_sends_only_each_chats_prepared_messages(self):
        from contextlib import nullcontext
        import json
        from bridge.bridge import OpenAIBackend
        from bridge.contextpacks import context_instructions

        with patch("openai.OpenAI") as sdk, patch("bridge.bridge.sdk_http_client"):
            backend = OpenAIBackend("mock-model", "fake-key")
        response = {"type": "response.completed", "response": {"output": [
            {"type": "message", "content": [{"type": "output_text", "text": "model answer"}]},
        ]}}
        create = sdk.return_value.responses.with_streaming_response.create
        create.side_effect = lambda **_: nullcontext(Mock(iter_bytes=Mock(
            return_value=[f"data: {json.dumps(response)}\n\n".encode()])))
        backend.answer("legacy chat")
        create.reset_mock()
        self.host.backend = backend
        first = self.host.store.create(pack="Physics")
        self.host.store.append(first.id, "user", "first history")
        second = self.host.store.create(pack="Calculus")
        self.host.store.append(second.id, "user", "second earlier question")
        self.host.store.append(second.id, "assistant", "second history")
        material = {"Physics": "force", "Calculus": "derivative"}
        system = [{"role": "system", "content": SYSTEM_PROMPT}] if SYSTEM_PROMPT else []
        with patch.object(self.host.packs, "text", side_effect=material.get):
            self.host.on_request(1, b"second question")
            self.host.on_action(f"session.select {first.id}".encode())
            self.host.on_request(2, b"first question")
        for request, pack, messages in zip(create.call_args_list, ["Calculus", "Physics"], [
                [{"role": "user", "content": "second earlier question"},
                 {"role": "assistant", "content": "second history"},
                 {"role": "user", "content": "second question"}],
                [{"role": "user", "content": "first history"},
                 {"role": "user", "content": "first question"}],
        ], strict=True):
            self.assertEqual(request.kwargs["input"], system + [
                {"role": "system", "content": context_instructions(pack, material[pack])},
            ] + messages)
            self.assertIs(request.kwargs["store"], False)
        self.assertEqual([m["content"] for m in backend.messages], ["legacy chat", "model answer"])

    def test_session_limit_refuses_before_model_even_when_user_turn_crosses_it(self):
        from bridge import sessions

        session = self.host.store.active()
        path = self.host.store.directory / f"{session.id}.json"
        initial = path.read_bytes()
        for limit in (len(initial) - 1, len(initial)):
            with self.subTest(limit=limit), patch.object(sessions, "MAX_REQUEST_SESSION_BYTES", limit), \
                    patch.object(self.host.backend, "complete") as complete, \
                    patch.object(self.host.store, "append", wraps=self.host.store.append) as append:
                self.sent.clear()
                self.host.on_request(1, b"Hello")
                self.assertEqual(self.sent[-1], (OP_ERROR, 1, 0,
                    b"This chat is too long; start a new chat (cat)"))
                complete.assert_not_called()
                self.assertEqual(append.call_count, int(limit == len(initial)))
        self.assertEqual([m["role"] for m in self.host.store.active().messages], ["user"])

    def test_failed_assistant_save_still_displays_answer(self):
        from bridge.pagehost import KIND_AI

        append = self.host.store.append

        def save(session_id, role, content, **kwargs):
            if role == "assistant":
                raise OSError("disk full")
            return append(session_id, role, content, **kwargs)

        with patch.object(self.host, "_complete", return_value="Answer"), \
                patch.object(self.host.store, "append", side_effect=save), \
                patch.object(self.host, "send_image", wraps=self.host.send_image) as image, \
                patch.object(self.host.render, "render_markdown", wraps=self.host.render.render_markdown) as render, \
                self.assertLogs("nspireai.pagehost", level="WARNING") as logs:
            self.host.on_request(1, b"Question")
        self.assertIn("OSError: disk full", logs.output[0])
        render.assert_any_call("Answer", self.host.cfg)
        self.assertIn(KIND_AI, [call.args[0] for call in image.call_args_list])
        self.assertIn(OP_RESPONSE, self.opcodes())
        self.assertEqual([m["role"] for m in self.host.store.active().messages], ["user"])

    def test_refresh_coalesces_reconnects_during_initial_scan_and_refresh(self):
        workers = []
        host = self.host

        def initial():
            for _ in range(3):
                host.queue_refresh()

        def refresh():
            if refresh_mock.call_count == 1:
                for _ in range(3):
                    host.queue_refresh()

        with patch("bridge.pagehost.threading.Thread", side_effect=lambda target, **_: Mock(
                start=lambda: workers.append(target))) as thread, \
                patch.object(host, "load_words", side_effect=initial) as load, \
                patch.object(host, "_refresh_words", side_effect=refresh) as refresh_mock:
            host.queue_refresh(initial=True)
            self.assertEqual(len(workers), 1)
            workers[0]()
            thread.assert_called_once()
            load.assert_called_once()
            self.assertEqual(refresh_mock.call_count, 2)
            host.queue_refresh()
            self.assertEqual(len(workers), 2)

    def test_queued_question_keeps_origin_history_and_pack_across_menu_switch(self):
        from bridge.navnet_bridge import OP_ACTION, OP_REQUEST
        from bridge.test_navnet_bridge import PageDispatchTests, make_bridge

        host = self.host
        original = host.store.create(pack="Course")
        host.store.append(original.id, "user", "Earlier question")
        host.store.append(original.id, "assistant", "Original history")
        other = host.store.create()
        host.store.append(other.id, "assistant", "Other history")
        host.store.select(original.id)
        bridge, _, _ = make_bridge()
        bridge.page_conversation = bridge.conversation_id = 7
        bridge.page_host = host
        bridge._page_host = Mock(return_value=host)
        bridge.executor = PageDispatchTests.Inline()
        bridge.ui_executor = PageDispatchTests.Inline()
        with patch.object(host.packs, "text", return_value="Course material"), \
                patch.object(host, "_complete", return_value="Saved answer") as complete:
            bridge.handle(OP_REQUEST, 41, 7, b"Queued question")
            bridge.handle(OP_ACTION, 42, 7, f"session.select {other.id}".encode())
            bridge.ui_executor.run()
            self.assertEqual(host.store.active().id, other.id)
            self.sent.clear()
            bridge.executor.run()
        messages = complete.call_args.args[0]
        self.assertIn("Course material", messages[-4]["content"])
        self.assertEqual([m["content"] for m in messages[-2:]], ["Original history", "Queued question"])
        self.assertEqual(host.store.get(other.id).messages[-1]["content"], "Other history")
        self.assertEqual(host.store.get(original.id).messages[-1]["content"], "Saved answer")

    def test_cancel_during_model_call_blocks_answer_save_and_send(self):
        from bridge.navnet_bridge import OP_CANCEL, OP_REQUEST
        from bridge.test_navnet_bridge import PageDispatchTests, make_bridge

        host = self.host
        bridge, _, _ = make_bridge()
        bridge.page_conversation = bridge.conversation_id = 7
        bridge.page_host = host
        bridge._page_host = Mock(return_value=host)
        bridge.executor = PageDispatchTests.Inline()
        bridge.ui_executor = PageDispatchTests.Inline()

        def cancel(*_args, **_kwargs):
            self.sent.clear()
            bridge.handle(OP_CANCEL, 41, 7, b"")
            return "Canceled answer"

        with patch.object(host, "_complete", side_effect=cancel):
            bridge.handle(OP_REQUEST, 41, 7, b"Question")
            bridge.ui_executor.run()
            bridge.executor.run()
        self.assertEqual([m["role"] for m in host.store.active().messages], ["user"])
        self.assertEqual(self.sent, [])

    def test_context_refresh_exception_logs_omit_file_contents(self):
        self.host.words = Mock(ready=True)
        self.host.words.refresh.side_effect = ValueError("private file contents")
        with patch.object(self.host.packs, "refresh", side_effect=ValueError("private pack contents")), \
                self.assertLogs("nspireai.pagehost", level="WARNING") as logs:
            self.host._refresh_words()
        self.assertEqual(len(logs.output), 2)
        self.assertNotIn("private", str(logs.output))

    def test_backend_exception_does_not_log_request_or_response_contents(self):
        with patch.object(self.host, "_complete", side_effect=ValueError("private question and answer")), \
                self.assertLogs("nspireai.pagehost", level="ERROR") as logs:
            self.host.on_request(1, b"hello")
        self.assertNotIn("private question and answer", str(logs.output))
        self.assertIn("ValueError", str(logs.output))
    def setUp(self):
        self.sent: list[tuple[int, int, int, bytes]] = []
        self.home = tempfile.TemporaryDirectory()
        self.host = PageHost(lambda *frame: self.sent.append(frame), EchoBackend(),
                             home=Path(self.home.name))
        self.host.web = None    # these tests never reach the network
        # Complete HELLO refreshes before their temporary home is removed.
        thread = patch("bridge.pagehost.threading.Thread", side_effect=self.inline_thread)
        thread.start()
        self.addCleanup(thread.stop)

    @staticmethod
    def inline_thread(target, **kwargs):
        return Mock(start=target, is_alive=Mock(return_value=False))

    def tearDown(self):
        self.home.cleanup()

    def opcodes(self) -> list[int]:
        return [frame[0] for frame in self.sent]

    def test_usage_limit_reaches_calculator_as_short_ascii_message(self):
        from bridge.chatgpt_auth import ChatGPTUsageLimit
        with patch.object(self.host, "_complete", side_effect=ChatGPTUsageLimit()), \
                self.assertLogs("nspireai.pagehost", level="ERROR"):
            self.host.on_request(1, b"hello")
        errors = [frame[3] for frame in self.sent if frame[0] == OP_ERROR]
        self.assertEqual(errors, [b"ChatGPT usage limit reached. Manage usage in ChatGPT settings."])
        self.assertLess(len(errors[0]), 90)

    def test_hello_sends_state_screens_and_history(self):
        self.host.on_hello(7, b"v=2;w=320;h=240;bpp=4;max=224;n=0;sid=0;mv=0")
        ops = self.opcodes()
        self.assertEqual(ops[0], OP_STATE)
        self.assertIn(OP_SCREEN, ops)
        self.assertIn(OP_CLEAR, ops)
        self.assertTrue(all(frame[2] == 7 for frame in self.sent))
        screens = [imagecodec.decode_screen(f[3]) for f in self.sent if f[0] == OP_SCREEN]
        self.assertIn(SCREEN_ROOT, [screen[0] for screen in screens])
        for screen in screens:
            self.assertLessEqual(screen[5], 222)

        # A reconnecting page gets everything again: it may have noted the
        # menu version and session from a transfer that never completed.
        state = self.sent[0][3].decode()
        fields = parse_kv(state)
        self.sent.clear()
        hello = f"v=2;n=9;sid={fields['s']};mv={fields['mv']}".encode()
        self.host.on_hello(7, hello)
        self.assertIn(OP_SCREEN, self.opcodes())
        self.assertIn(OP_CLEAR, self.opcodes())

    def test_hello_accepts_callback_direct_marker(self):
        for direct in (0, 1):
            with self.subTest(direct=direct):
                self.sent.clear()
                self.host.on_hello(7, f"v=2;max=224;n=0;sid=0;mv=0;d={direct}".encode())
                self.assertEqual(self.opcodes()[0], OP_STATE)
                self.assertIn(OP_SCREEN, self.opcodes())
                self.assertIn(OP_CLEAR, self.opcodes())
                self.assertTrue(all(frame[2] == 7 for frame in self.sent))

    def test_history_caps_saved_user_text_before_math_without_rewriting_transcript(self):
        session = self.host.store.active()
        prefix = "x" * PAGE_REQUEST_BYTES
        content = prefix + " tail after the display cap"
        label = "y" * MAX_USER_LABEL_CHARS
        self.host.store.append(session.id, "user", content, cmd=label + " long label")
        transcript = self.host.store.directory / f"{session.id}.json"
        before = transcript.read_bytes()
        with patch("bridge.pagehost.auto_math", return_value="processed") as math, \
                patch.object(self.host.render, "render_user_turn") as render, \
                patch.object(self.host, "send_image"):
            self.host.send_history()
        math.assert_called_once_with(prefix)
        render.assert_called_once_with(f"[{label}] processed\n" + self.host.render.TRUNCATED_NOTE, self.host.cfg)
        self.assertEqual(transcript.read_bytes(), before)

    def test_answer_for_a_chat_the_user_left_is_not_shown(self):
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        first = self.host.store.active()

        class Switching:
            def complete(inner, messages, effort=None):
                self.host.on_action(b"session.new")  # the user switches meanwhile
                return "late answer"

        self.host.backend = Switching()
        self.sent.clear()
        self.host.on_request(9, b"#think:off \x1fquestion")
        self.assertEqual(self.host.store.get(first.id).messages[-1]["content"], "late answer")
        blocks = [imagecodec.decode_block(f[3]) for f in self.sent if f[0] == OP_BLOCK]
        self.assertNotIn(imagecodec.KIND_ASSISTANT, [b[0] for b in blocks[1:]])
        self.assertIn(OP_RESPONSE, self.opcodes())

    def test_failed_assistant_save_only_shows_answer_in_its_origin_chat(self):
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        append = self.host.store.append

        def fail_assistant(session_id, role, *args, **kwargs):
            if role == "assistant":
                raise OSError("disk full")
            return append(session_id, role, *args, **kwargs)

        for switch, notice in ((False, "This answer could not be saved."),
                               (True, "The answer could not be saved.")):
            with self.subTest(switch=switch):
                def complete(messages, effort=None):
                    if switch:
                        self.host.on_action(b"session.new")
                    return "unsaved answer"

                self.host.backend = Mock(supports_tools=False, complete=complete)
                self.sent.clear()
                with patch.object(self.host.store, "append", side_effect=fail_assistant), \
                        patch.object(self.host, "send_info") as info, \
                        patch.object(self.host.render, "render_markdown",
                                     wraps=self.host.render.render_markdown) as render:
                    self.host.on_request(9, b"question")
                info.assert_called_once_with(notice, live=ANY)
                renders = [call.args[0] for call in render.call_args_list]
                self.assertEqual("unsaved answer" in renders, not switch)
                self.assertIn(OP_RESPONSE, self.opcodes())

    def test_answer_for_a_deleted_chat_is_dropped(self):
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        first = self.host.store.active()

        class Deleting:
            def complete(inner, messages, effort=None):
                # The user deletes the chat meanwhile; the fresh chat that the
                # store creates gets the same number.
                self.host.on_action(f"session.delete {first.id}".encode())
                self.assertEqual(self.host.store.active().id, first.id)
                return "late answer"

        self.host.backend = Deleting()
        self.sent.clear()
        self.host.on_request(9, b"#think:off \x1fquestion")
        self.assertEqual(self.host.store.active().messages, [])
        blocks = [imagecodec.decode_block(f[3])[0] for f in self.sent if f[0] == OP_BLOCK]
        self.assertNotIn(imagecodec.KIND_ASSISTANT, blocks)
        self.assertIn(OP_RESPONSE, self.opcodes())

    def test_setup_problems_are_shown_not_stored(self):
        from bridge.bridge import SetupNeededBackend

        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        self.host.backend = SetupNeededBackend("set the key")
        self.sent.clear()
        self.host.on_request(9, b"#think:off \x1fhello")
        kinds = [imagecodec.decode_block(f[3])[0] for f in self.sent if f[0] == OP_BLOCK]
        self.assertEqual(kinds[-1], imagecodec.KIND_INFO)
        self.assertIn(OP_RESPONSE, self.opcodes())
        roles = [m["role"] for m in self.host.store.active().messages]
        self.assertEqual(roles, ["user"])

    def test_request_renders_user_turn_answer_and_completes(self):
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        self.sent.clear()
        self.host.on_request(42, b"#think:low #cmd:solve x^2=4")
        ops = self.opcodes()
        self.assertEqual(ops[0], OP_BLOCK)
        self.assertEqual(ops[-2:], [OP_RESPONSE, OP_STATE])
        user_block = imagecodec.decode_block(self.sent[0][3])
        self.assertEqual(user_block[0], imagecodec.KIND_USER)
        self.assertEqual(user_block[4], 42)  # replaces the page's local echo
        response = next(f for f in self.sent if f[0] == OP_RESPONSE)
        self.assertEqual((response[1], response[3]), (42, b""))
        session = self.host.store.active()
        self.assertEqual([m["role"] for m in session.messages], ["user", "assistant"])
        self.assertEqual(session.messages[0]["content"], "x^2=4")  # tags stripped

    def test_answer_budget_includes_queue_and_context_preparation(self):
        import threading

        from bridge.bridge import OpenAIBackend
        from bridge.model_limits import AnswerBudget, MAX_ANSWER_SECONDS
        from bridge.test_navnet_bridge import OP_REQUEST, PageDispatchTests, make_bridge

        received_at, queue_seconds, preparation_seconds, model_seconds = 100, 1, 20, 222
        now = [received_at]
        remaining = []

        def prepare(*args):
            now[0] += preparation_seconds
            return [{"role": "user", "content": "question"}]

        def respond(messages, budget):
            remaining.append(budget.deadline - now[0])
            now[0] += model_seconds
            return budget.add("too late")

        backend = OpenAIBackend.__new__(OpenAIBackend)
        backend._answer_lock = threading.Lock()
        backend._response = respond
        self.host.backend = backend
        bridge, _, _ = make_bridge()
        bridge.page_host = self.host
        bridge.page_host_lock = threading.Lock()
        bridge.backend_lock = threading.Lock()
        bridge.conversation_id = bridge.page_conversation = 7
        bridge.ui_executor = PageDispatchTests.Inline()
        bridge.executor = PageDispatchTests.Inline()
        with patch("bridge.navnet_bridge.AnswerBudget", side_effect=lambda: AnswerBudget(lambda: now[0])), \
                patch.object(self.host, "_context", side_effect=prepare), \
                self.assertLogs("nspireai.pagehost", level="ERROR"):
            bridge.handle(OP_REQUEST, 1, 7, b"question")
            now[0] += queue_seconds
            bridge.ui_executor.run()
            bridge.executor.run()
        self.assertEqual(remaining, [MAX_ANSWER_SECONDS - queue_seconds - preparation_seconds])
        self.assertIn(b"ChatGPT answer timed out", [f[3] for f in self.sent if f[0] == OP_ERROR])
        self.assertEqual([m["role"] for m in self.host.store.active().messages], ["user"])

    def test_context_is_kept_per_session(self):
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        self.host.on_request(1, b"first question")
        self.host.on_request(2, b"second question")
        first = self.host.store.active()
        self.assertIn("turn 2", first.messages[-1]["content"])
        self.host.on_action(b"session.new")
        self.host.on_request(3, b"new chat question")
        self.assertIn("turn 1", self.host.store.active().messages[-1]["content"])
        self.host.on_action(f"session.select {first.id}".encode())
        self.assertEqual(self.host.store.active().id, first.id)

    def test_preview(self):
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        self.sent.clear()
        self.host.on_preview(5, b"hello")
        self.assertEqual(self.sent[-1][0], OP_PREVIEW)
        self.assertEqual(self.sent[-1][3], b"")  # nothing to typeset
        self.host.on_preview(6, b"x^2 + \\frac{1}{")
        frame = self.sent[-1]
        self.assertEqual((frame[0], frame[1]), (OP_PREVIEW, 6))
        block = imagecodec.decode_block(frame[3])
        self.assertLessEqual(block[3], PREVIEW_MAX_H)

    def test_sessions_screen_and_delete(self):
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        self.host.on_action(b"session.new")
        self.sent.clear()
        self.host.on_action(b"session.list")
        screen = imagecodec.decode_screen(self.sent[-1][3])
        self.assertEqual(screen[1] & 1, 1)  # shown immediately
        keys = {key.key for key in screen[2]}
        self.assertTrue({"1", "2", "9", "c", "0"} <= keys)
        active = self.host.store.active().id
        self.host.on_action(f"session.delete {active}".encode())
        self.assertNotEqual(self.host.store.active().id, active)

    def test_deleting_the_only_chat_refreshes_state_and_clears_history(self):
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        before = self.host.store.active()
        self.host.store.append(before.id, "user", "Old chat")
        self.sent.clear()

        self.host.on_action(f"session.delete {before.id}".encode())

        after = self.host.store.active()
        self.assertEqual(after.id, before.id)
        self.assertNotEqual(after.created, before.created)
        self.assertEqual(after.messages, [])
        self.assertEqual(self.opcodes(), [OP_STATE, OP_CLEAR, OP_SCREEN])

    def test_unknown_action_does_not_raise(self):
        self.host.on_action(b"no.such.action 1")

    def pack(self, name="Physics", text="Pack reference"):
        path = Path(self.home.name) / "context" / name / "Lect 7.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_pack_screen_pages_keys_and_labels(self):
        for number in range(10):
            self.pack(f"Pack{number}")
        with patch.object(self.host, "_screen", wraps=self.host._screen) as screen:
            self.host.on_action(b"pack.list")
            args = screen.call_args.args
            self.assertEqual(args[:2], (SCREEN_PACKS, "New chat with context"))
            items = args[2]
            self.assertEqual([item[0] for item in items], list("1234567890"))
            self.assertEqual(items[0], ("1", "Pack0 · 1k tokens", ACT_SEND, b"pack.new 0"))
            self.assertEqual(items[-2], ("9", "more…", ACT_SEND_STAY, b"pack.list 1"))
            self.assertEqual(items[-1], ("0", "back", ACT_SEND_STAY, b"session.list"))
            self.assertEqual(args[3], "pack text goes with each question · esc = close")
            self.assertTrue(screen.call_args.kwargs["show"])
            self.host.on_action(b"pack.list 1")
            items = screen.call_args.args[2]
            self.assertEqual([item[0] for item in items], list("1290"))
            self.assertEqual(items[0][3], b"pack.new 8")
        decoded = imagecodec.decode_screen(self.sent[-1][3])
        self.assertEqual(decoded[0], SCREEN_PACKS)
        self.assertTrue(decoded[1] & 1)
        self.assertEqual(self.host._pack_names, [f"Pack{n}" for n in range(10)])

    def test_one_pack_has_no_more_key_and_shows_cut(self):
        from bridge.contextpacks import ContextPacks
        self.pack(text="line\n" + "x" * 300)
        self.host.packs = ContextPacks(Path(self.home.name), max_chars=50)
        with patch.object(self.host, "_screen", wraps=self.host._screen) as screen:
            self.host.on_action(b"pack.list")
        items = screen.call_args.args[2]
        self.assertEqual([item[0] for item in items], ["1", "0"])
        self.assertEqual(items[0][1], "Physics · 1k tokens · cut")

    def test_no_packs_screen_and_info(self):
        with patch.object(self.host, "_screen", wraps=self.host._screen) as screen, \
                patch.object(self.host, "send_info") as info:
            self.host.on_action(b"pack.list")
        args = screen.call_args.args
        self.assertEqual(args[1], "No context packs on the PC")
        self.assertEqual(args[2], [("0", "back", ACT_SEND_STAY, b"session.list")])
        self.assertEqual(args[3], "put files in NspireAI\\context\\<pack>")
        info.assert_called_once_with(str(Path(self.home.name) / "context" / "<pack name>"))

    def test_pack_new_state_and_chats_label(self):
        self.pack()
        self.host.on_action(b"pack.list")
        self.sent.clear()
        with patch.object(self.host, "send_info") as info:
            self.host.on_action(b"pack.new 0")
        session = self.host.store.active()
        self.assertEqual(session.pack, "Physics")
        self.assertEqual(self.opcodes(), [OP_STATE, OP_CLEAR])
        fields = parse_kv(self.sent[0][3].decode())
        self.assertEqual(fields["t"], "Physics: New cha")
        info.assert_called_once_with(
            "Context pack: Physics. Each question also sends its text (about 1k tokens), "
            "so answers take a little longer and use more of your ChatGPT plan.")
        with patch.object(self.host, "_screen", wraps=self.host._screen) as screen:
            self.host.send_sessions_screen()
        items = screen.call_args.args[2]
        self.assertIn("[Physics] New chat", items[0][1])
        self.assertIn(("c", "New chat with context", ACT_SEND_STAY, b"pack.list"), items)

    def test_pack_request_has_system_pack_then_history(self):
        self.pack(text="reference " * 4000)  # larger than the history cap
        self.host.store.create(pack="Physics")
        calls = []

        class Recording(EchoBackend):
            def complete(inner, messages, effort=None):
                calls.append(messages)
                return super().complete(messages, effort=effort)

        self.host.backend = Recording()
        with patch("bridge.pagehost.SYSTEM_PROMPT", "test prompt"):
            self.host.on_request(1, b"question")
            self.host.on_request(2, b"follow up")
        self.assertEqual(calls[0][0], {"role": "system", "content": "test prompt"})
        self.assertEqual(calls[0][1]["role"], "system")
        pack = calls[0][1]["content"]
        self.assertIn("<context_material>", pack)
        self.assertGreater(len(pack), 24000)
        self.assertEqual([m["role"] for m in calls[0]], ["system", "system", "user"])
        self.assertEqual(calls[1][1], calls[0][1])
        self.assertIn(f"context pack {len(pack)} chars", self.host.store.active().messages[-1]["content"])

    def test_missing_pack_warns_and_answers_without_it(self):
        self.host.store.create(pack="Physics")
        with patch.object(self.host, "send_info") as info:
            self.host.on_request(1, b"question")
        info.assert_called_once_with("Context pack Physics is not on this PC; answering without it.", live=ANY)
        answer = self.host.store.active().messages[-1]["content"]
        self.assertEqual(answer, "Echo (turn 1, think default): question")

    def test_empty_pack_says_it_has_no_text_and_answers_without_it(self):
        self.pack(text="")
        self.host.store.create(pack="Physics")
        with patch.object(self.host, "send_info") as info:
            self.host.on_request(1, b"question")
        info.assert_called_once_with("Context pack Physics has no readable text; answering without it.", live=ANY)
        self.assertEqual(self.host.store.active().messages[-1]["content"],
                         "Echo (turn 1, think default): question")

    def test_pack_with_exhausted_cache_budget_warns_and_sends_no_context(self):
        from bridge import contextpacks, wordcomplete

        self.pack(name="A", text="placeholder")
        self.pack(text="placeholder")
        self.host.store.create(pack="Physics")
        with patch.object(contextpacks, "CONTEXT_CACHE_BUDGET_BYTES", 290), \
                patch.object(wordcomplete, "extract_pages", return_value=["a" * 160]) as extract, \
                patch.object(self.host, "send_info") as info:
            self.host.on_request(1, b"question")
        info.assert_called_once_with("Context pack Physics has no readable text; answering without it.", live=ANY)
        self.assertEqual(self.host.store.active().messages[-1]["content"],
                         "Echo (turn 1, think default): question")
        extract.assert_called_once()

    def test_invalid_pack_index_and_removed_pack(self):
        path = self.pack()
        self.host.on_action(b"pack.list")
        before = self.host.store.active().id
        for arg in ("-1", "99", "nonsense", ""):
            with patch.object(self.host, "send_info") as info:
                self.host.on_action(f"pack.new {arg}".encode())
            info.assert_called_once_with("That context pack is no longer on the PC.")
            self.assertEqual(self.host.store.active().id, before)
        path.unlink()
        with patch.object(self.host, "send_info") as info:
            self.host.on_action(b"pack.new 0")
        self.assertEqual(info.call_args_list[0].args, ("That context pack is no longer on the PC.",))
        self.assertEqual(self.host.store.active().id, before)

    def test_hello_refreshes_packs_without_ready_words(self):
        with patch.object(self.host.packs, "refresh") as refresh:
            self.host.on_hello(7, b"v=2")
        refresh.assert_called_once_with()
        self.host.words = Mock(ready=True)
        self.host.words.refresh.side_effect = ValueError("broken suggestions")
        with patch.object(self.host.packs, "refresh") as refresh:
            self.host._refresh_words()
        refresh.assert_called_once_with()

    def test_static_menus_leave_room_for_chats_and_packs(self):
        from bridge.pagehost import DYNAMIC_SCREENS, PAGE_MAX_SCREENS
        many = [[Mock(display=f"item {n}", type="insert", text="x")] for n in range(40)]
        with patch.object(self.host.commands, "pages", return_value=many),                 self.assertLogs("nspireai.pagehost", level="WARNING") as logs:
            screens = self.host.build_screens()
        self.assertIn("command pages left out", str(logs.output))
        self.assertLessEqual(len(screens) + len(DYNAMIC_SCREENS), PAGE_MAX_SCREENS)
        ids = {screen[0] for screen in screens}
        self.assertIn(SCREEN_ROOT, ids)
        for index in range(len(self.host.commands.categories[:5])):
            self.assertIn(10 + 10 * index, ids)   # every root entry keeps its first page

    def test_help_pages_fit_before_cropping(self):
        cfg = self.host.render.RenderConfig(**{**self.host.cfg.__dict__, "width": MENU_WIDTH,
                                              "max_height": 3000, "font_size": 12})
        for index, text in enumerate(HELP_PAGES):
            with self.subTest(page=index):
                image = self.host.render.render_markdown(text, cfg)
                self.assertLessEqual(image.height, MENU_HEIGHT)
        self.assertLessEqual(3 + len(HELP_PAGES), 10)   # help ids stay below the category pages


class FakeWeb(WebTools):
    def __init__(self):
        super().__init__(searcher=self.record_search)
        self.calls: list[str] = []
        self.questions: list[str] = []

    def record_search(self, query, max_results):
        self.calls.append(query)
        return [SearchResult("Example", "https://example.com/", "a result")]

    def session(self, user_text="", **kwargs):
        self.questions.append(user_text)
        return super().session(user_text, **kwargs)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.sent: list[tuple[int, int, int, bytes]] = []
        self.home = tempfile.TemporaryDirectory()
        self.host = PageHost(lambda *frame: self.sent.append(frame), EchoBackend(),
                             home=Path(self.home.name))
        self.host.web = FakeWeb()
        thread = patch("bridge.pagehost.threading.Thread", side_effect=PageHostTests.inline_thread)
        thread.start()
        self.addCleanup(thread.stop)
        self.host.on_hello(7, b"v=2;n=0;sid=0;mv=0")
        self.sent.clear()

    def tearDown(self):
        self.home.cleanup()

    def kinds(self) -> list[int]:
        return [imagecodec.decode_block(frame[3])[0] for frame in self.sent if frame[0] == OP_BLOCK]

    def test_the_model_is_given_the_tools_and_progress_is_shown(self):
        self.assertTrue(self.host.web_enabled)
        self.host.on_request(9, b"#think:off \x1fsearch ti nspire")
        self.assertEqual(self.host.web.questions, ["search ti nspire"])
        self.assertEqual(self.host.web.calls, ["ti nspire"])
        # the question, a note about the search, the answer
        self.assertEqual(self.kinds(), [imagecodec.KIND_USER, imagecodec.KIND_INFO,
                                        imagecodec.KIND_ASSISTANT])
        stored = self.host.store.active().messages
        self.assertIn("example.com", stored[-1]["content"])
        # The calculator prompt comes first, then the user's turn.
        context = self.host._context(self.host.store.active().id, None, "x")
        self.assertEqual(context[0], {"role": "system", "content": SYSTEM_PROMPT})
        self.assertIn("show the work", context[0]["content"])
        self.assertEqual(context[1]["role"], "user")

    def test_the_menu_switches_it_off_and_the_choice_is_kept(self):
        version = self.host.menu_version
        self.host.on_action(b"web.toggle")
        self.assertFalse(self.host.web_enabled)
        self.assertNotEqual(self.host.menu_version, version)   # the page fetches the menu again
        self.assertIn(OP_SCREEN, [frame[0] for frame in self.sent])
        self.sent.clear()
        self.host.on_request(10, b"#think:off \x1fsearch ti nspire")
        self.assertEqual(self.host.web.calls, [])
        self.assertEqual(self.kinds(), [imagecodec.KIND_USER, imagecodec.KIND_ASSISTANT])

        again = PageHost(lambda *frame: None, EchoBackend(), home=Path(self.home.name))
        again.web = FakeWeb()
        self.assertFalse(again.web_enabled)
        again.on_action(b"web.toggle")
        self.assertTrue(again.web_enabled)

    def test_tools_recheck_permission_during_an_answer(self):
        def complete(messages, effort=None, tools=None, progress=None):
            self.assertIn("example.com", tools.call("web_search", '{"query":"first"}'))
            self.host.on_action(b"web.toggle")
            self.assertEqual(tools.call("web_search", '{"query":"second"}'),
                             "error: web access is off")
            self.assertEqual(tools.call("open_url", '{"url":"https://example.com/"}'),
                             "error: web access is off")
            return "done"

        self.host.backend = Mock(supports_tools=True, complete=complete)
        self.host.on_request(9, b"question")
        self.assertEqual(self.host.web.calls, ["first"])
        self.assertEqual(self.host.store.active().messages[-1]["content"], "done")

    def test_deleting_bound_chat_blocks_tools_and_model_followups(self):
        from bridge.chatgpt_backend import ChatGPTPlanBackend
        from bridge.model_limits import CHAT_DELETED
        from bridge.test_bridge import FakeCall, FakeMessage, chat_backend
        from bridge.test_chatgpt import FakeHTTP, completed, credentials

        arguments = '{"query":"example"}'
        plan_call = dict(type="function_call", call_id="first", name="web_search", arguments=arguments)
        http = FakeHTTP(streams=[completed(output=[plan_call]), completed()])
        plan = ChatGPTPlanBackend(auth=Mock(credentials=Mock(return_value=credentials())), http=http)
        api, completions = chat_backend([
            FakeMessage("", [FakeCall("first", "web_search", arguments)]), FakeMessage("unused"),
        ])
        for backend, requests in ((plan, http.bodies), (api, completions.requests)):
            with self.subTest(backend=type(backend).__name__):
                self.host.backend = backend
                first = self.host.store.active()
                self.sent.clear()
                tools_session = self.host.web.session
                results = []

                def session(*args, **kwargs):
                    tools = tools_session(*args, **kwargs)
                    call = tools.call

                    def delete_then_call(name, arguments):
                        self.host.on_action(f"session.delete {first.id}".encode())
                        result = call(name, arguments)
                        results.append(result)
                        return result

                    tools.call = delete_then_call
                    return tools

                with patch.object(self.host.web, "session", side_effect=session), \
                        self.assertLogs("nspireai.pagehost", level="ERROR"):
                    self.host.on_request(9, b"search example")

                self.assertEqual(results, ["error: web access is off"])
                self.assertEqual(self.host.web.calls, [])
                self.assertEqual(len(requests), 1)
                self.assertEqual([frame[3] for frame in self.sent if frame[0] == OP_ERROR],
                                 [CHAT_DELETED.encode("ascii")])
                self.assertEqual(self.host.store.active().id, first.id)
                self.assertEqual(self.host.store.active().messages, [])

    def test_closing_the_page_blocks_tools_and_model_followups(self):
        from bridge.chatgpt_backend import ChatGPTPlanBackend
        from bridge.test_chatgpt import FakeHTTP, completed, credentials

        arguments = '{"query":"example"}'
        plan_call = dict(type="function_call", call_id="first", name="web_search", arguments=arguments)
        http = FakeHTTP(streams=[completed(output=[plan_call]), completed()])
        self.host.backend = ChatGPTPlanBackend(auth=Mock(credentials=Mock(return_value=credentials())), http=http)
        page_open = [True]
        tools_session = self.host.web.session
        results = []

        def session(*args, **kwargs):
            tools = tools_session(*args, **kwargs)
            call = tools.call

            def close_then_call(name, arguments):
                page_open[0] = False
                result = call(name, arguments)
                results.append(result)
                return result

            tools.call = close_then_call
            return tools

        with patch.object(self.host.web, "session", side_effect=session), \
                self.assertLogs("nspireai.pagehost", level="ERROR"):
            self.host.on_request(9, b"search example", live=lambda: page_open[0])

        self.assertEqual(results, ["error: web access is off"])
        self.assertEqual(self.host.web.calls, [])
        self.assertEqual(len(http.bodies), 1)

    def test_failed_setting_write_preserves_saved_permission(self):
        self.assertTrue(self.host.set_web(True))
        version = self.host.menu_version
        replace = os.replace

        def fail_settings(source, destination):
            if Path(destination).name == "settings.json":
                raise PermissionError("settings locked")
            return replace(source, destination)

        with patch("bridge.pagehost.os.replace", side_effect=fail_settings), \
                patch.object(self.host, "send_info") as info:
            self.host.on_action(b"web.toggle")
        info.assert_called_once_with("Could not save the web setting")
        self.assertTrue(self.host.web_enabled)
        self.assertEqual(self.host.settings, self.host._load_settings())
        self.assertEqual(self.host.menu_version, version)

    def test_without_tools_the_menu_has_no_switch(self):
        self.host.web = None
        self.assertFalse(self.host.web_enabled)
        self.host.on_action(b"web.toggle")   # an old menu still on the page: ignored
        self.assertFalse(self.host.web_enabled)
        self.sent.clear()
        self.host.on_request(11, b"#think:off \x1fsearch ti nspire")
        self.assertEqual(self.kinds(), [imagecodec.KIND_USER, imagecodec.KIND_ASSISTANT])

    def test_notes_are_limited(self):
        class Chatty:
            supports_tools = True

            def complete(inner, messages, effort=None, tools=None, progress=None):
                for number in range(30):
                    progress(f"Searching: {number}")
                return "done"

        self.host.backend = Chatty()
        self.host.on_request(12, b"#think:off \x1fquestion")
        self.assertEqual(self.kinds().count(imagecodec.KIND_INFO), 8)


if __name__ == "__main__":
    unittest.main()
