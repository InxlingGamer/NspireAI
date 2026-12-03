from __future__ import annotations

# unittest discover -s bridge adds bridge/ ahead of the repository.
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import json
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path

from bridge.bridge import EchoBackend


class FakeCall:
    def __init__(self, identifier, name, arguments):
        self.id = identifier
        self.function = type("Function", (), {"name": name, "arguments": arguments})()


class FakeMessage:
    def __init__(self, content=None, tool_calls=None, reasoning=None):
        self.content = content
        self.tool_calls = tool_calls
        if reasoning is not None:
            self.reasoning_content = reasoning


class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[dict] = []

    def create(self, **kwargs):
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        message = self.replies.pop(0) if self.replies else FakeMessage(
            tool_calls=[FakeCall("again", "web_search", '{"query": "more"}')])
        return type("Response", (), {"choices": [type("Choice", (), {"message": message})()]})()


class FakeTools:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def describe(self, name, arguments):
        return f"{name} {arguments}"

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        return f"result {len(self.calls)}"


def chat_backend(replies):
    from bridge.bridge import ChatCompletionsBackend

    backend = ChatCompletionsBackend.__new__(ChatCompletionsBackend)
    backend.model = "test-model"
    backend.messages = []
    backend._answer_lock = threading.Lock()
    backend.clock = time.monotonic
    completions = FakeCompletions(replies)
    backend.client = type("Client", (), {"chat": type("Chat", (), {"completions": completions})()})()
    return backend, completions


class ToolLoopTests(unittest.TestCase):
    QUESTION = [{"role": "system", "content": "s"}, {"role": "user", "content": "news?"}]

    def test_without_tools_the_request_is_unchanged(self):
        backend, completions = chat_backend([FakeMessage(" plain ")])
        self.assertEqual(backend.complete(self.QUESTION, effort="off"), "plain")
        self.assertNotIn("tools", completions.requests[0])
        self.assertEqual(completions.requests[0]["messages"], self.QUESTION)

    def test_tool_results_go_back_with_the_reasoning(self):
        backend, completions = chat_backend([
            FakeMessage("", [FakeCall("c1", "web_search", '{"query": "news"}'),
                             FakeCall("c2", "open_url", '{"url": "https://example.com/"}')],
                        reasoning="I should look this up"),
            FakeMessage("The answer."),
        ])
        tools, notes = FakeTools(), []
        answer = backend.complete(self.QUESTION, effort="high", tools=tools, progress=notes.append)
        self.assertEqual(answer, "The answer.")
        self.assertEqual(tools.calls, [("web_search", '{"query": "news"}'),
                                       ("open_url", '{"url": "https://example.com/"}')])
        self.assertEqual(len(notes), 2)
        first, second = completions.requests
        self.assertEqual(first["tool_choice"], "auto")
        self.assertEqual(first["reasoning_effort"], "high")
        self.assertEqual([tool["function"]["name"] for tool in first["tools"]],
                         ["web_search", "open_url"])
        self.assertIn("Today is 20", first["tools"][0]["function"]["description"])
        self.assertEqual(second["messages"][:2], self.QUESTION)
        turn = second["messages"][2]
        self.assertEqual(turn["role"], "assistant")
        self.assertEqual(turn["reasoning_content"], "I should look this up")
        self.assertEqual([call["id"] for call in turn["tool_calls"]], ["c1", "c2"])
        self.assertEqual(second["messages"][3:], [
            {"role": "tool", "tool_call_id": "c1", "content": "result 1"},
            {"role": "tool", "tool_call_id": "c2", "content": "result 2"},
        ])
        self.assertEqual(self.QUESTION[-1], {"role": "user", "content": "news?"})  # not modified

    def test_a_model_that_never_stops_searching_is_made_to_answer(self):
        from bridge.bridge import MAX_TOOL_ROUNDS

        backend, completions = chat_backend([])   # every reply asks for another search
        tools = FakeTools()
        backend.complete(self.QUESTION, tools=tools)
        self.assertEqual(len(tools.calls), MAX_TOOL_ROUNDS)
        self.assertEqual(len(completions.requests), MAX_TOOL_ROUNDS + 1)
        self.assertEqual(completions.requests[-1]["tool_choice"], "none")

    def test_a_failing_progress_note_does_not_cost_the_answer(self):
        backend, _completions = chat_backend([
            FakeMessage("", [FakeCall("c1", "web_search", "{}")]), FakeMessage("ok")])

        def broken(note):
            raise RuntimeError("the page went away")

        self.assertEqual(backend.complete(self.QUESTION, tools=FakeTools(), progress=broken), "ok")

    def test_echo_backend_exercises_the_tools(self):
        from bridge.bridge import EchoBackend

        tools, notes = FakeTools(), []
        answer = EchoBackend().complete([{"role": "user", "content": "search ti nspire"}],
                                        tools=tools, progress=notes.append)
        self.assertEqual(tools.calls, [("web_search", '{"query": "ti nspire"}')])
        self.assertIn("result 1", answer)
        self.assertEqual(len(notes), 1)
        self.assertIn("Echo", EchoBackend().complete([{"role": "user", "content": "search x"}]))


class SetupTests(unittest.TestCase):
    def test_api_redirect_is_an_error_and_does_not_resend_the_request(self):
        import httpx2
        from unittest.mock import patch
        from bridge.bridge import OpenAIBackend
        from bridge.chatgpt_auth import ChatGPTError

        requests = []

        class RedirectBody(httpx2.SyncByteStream):
            def __iter__(self):
                raise AssertionError("redirect body was read")

        def handler(request):
            requests.append(request)
            return httpx2.Response(307, headers={"Location": "https://other.invalid/v1/responses"},
                                   stream=RedirectBody())

        def client(**kwargs):
            return httpx2.Client(transport=httpx2.MockTransport(handler), **kwargs)

        with patch("openai.DefaultHttpxClient", side_effect=client):
            backend = OpenAIBackend("model", "fake", "https://api.invalid/v1")
            self.addCleanup(backend.client.close)
            with self.assertRaisesRegex(ChatGPTError, "HTTP redirect \\(307\\)"):
                backend.answer("Private question")
        self.assertEqual([str(request.url) for request in requests], ["https://api.invalid/v1/responses"])
        self.assertEqual(backend.messages, [])

    def test_sdk_completion_caps_success_and_error_before_parsing(self):
        import httpx2
        from unittest.mock import patch
        from bridge import http_limits
        from bridge.bridge import ChatCompletionsBackend, OpenAIBackend

        class Body(httpx2.SyncByteStream):
            closed = False

            def __iter__(self):
                yield b"\n\n"
                yield b"\xff\xff"
                raise AssertionError("response was read past the byte cap")

            def close(self):
                self.closed = True

        for backend_class in (ChatCompletionsBackend, OpenAIBackend):
            for status in (200, 400):
                with self.subTest(backend=backend_class.__name__, status=status):
                    body = Body()

                    def handler(request):
                        self.assertEqual(request.headers["accept-encoding"], "identity")
                        return httpx2.Response(status, stream=body)

                    def client(**kwargs):
                        return httpx2.Client(transport=httpx2.MockTransport(handler), **kwargs)

                    with patch("openai.DefaultHttpxClient", side_effect=client), \
                            patch.multiple(http_limits, MAX_HTTP_ANSWER_BYTES=3, MAX_HTTP_ERROR_BYTES=3):
                        backend = backend_class("model", "fake", "https://example.invalid")
                        self.addCleanup(backend.client.close)
                        with self.assertRaisesRegex(http_limits.ResponseLimitError, "download limit"):
                            backend.complete([{"role": "user", "content": "Question"}])
                    self.assertTrue(body.closed)

    def test_failed_api_response_disables_storage_and_removes_failed_turn(self):
        from unittest.mock import Mock
        from bridge.bridge import OpenAIBackend

        backend = OpenAIBackend.__new__(OpenAIBackend)
        backend.client = Mock()
        backend._answer_lock = threading.Lock()
        backend.client.responses.with_streaming_response.create.side_effect = RuntimeError("service unavailable")
        backend.model = "test-model"
        history = [{"role": "user", "content": "Earlier question"},
                   {"role": "assistant", "content": "Earlier answer"}]
        backend.messages = list(history)
        with self.assertRaisesRegex(RuntimeError, "service unavailable"):
            backend.answer("Private question")
        self.assertIs(backend.client.responses.with_streaming_response.create.call_args.kwargs["store"], False)
        self.assertEqual(backend.messages, history)

    def test_openai_api_backend_keeps_configuration_and_responses_path(self):
        from unittest.mock import Mock, patch
        from bridge.bridge import OpenAIBackend, make_backend

        with patch("openai.OpenAI") as sdk, patch("bridge.bridge.sdk_http_client") as http:
            stream = sdk.return_value.responses.with_streaming_response.create
            stream.return_value = nullcontext(Mock(iter_bytes=Mock(return_value=iter([
                b'data: {"type":"response.completed","response":{"output":[{"type":"message",'
                b'"content":[{"type":"output_text","text":"API answer"}]}]}}\n\n',
            ]))))
            backend = make_backend("openai", "api-model", "test-key", "https://api.invalid/v1", 17)
            self.assertIsInstance(backend, OpenAIBackend)
            http.assert_called_once_with(follow_redirects=False)
            sdk.assert_called_once_with(api_key="test-key", base_url="https://api.invalid/v1", timeout=17,
                                        http_client=http.return_value)
            self.assertEqual(backend.answer("Question"), "API answer")
            stream.assert_called_once_with(model="api-model",
                input=[{"role": "user", "content": "Question"}], store=False, stream=True)
            backend.reset()
            self.assertEqual(backend.messages, [])

    def test_api_stream_saves_refusals_and_marks_incomplete_answers(self):
        from unittest.mock import Mock, patch
        from bridge.bridge import ANSWER_CUT_NOTE, OpenAIBackend
        from bridge.chatgpt_auth import ChatGPTError

        refusal = "I cannot help with that request."
        partial = "This is the start of the answer."

        def terminal(kind, *parts):
            return {"type": kind, "response": {"output": [{"type": "message", "content": parts}]}}

        cases = (
            ([terminal("response.completed", {"type": "refusal", "refusal": refusal})], refusal),
            ([{"type": "response.refusal.delta", "delta": refusal}, terminal("response.completed")], refusal),
            ([terminal("response.incomplete", {"type": "output_text", "text": partial})],
             f"{partial}\n\n{ANSWER_CUT_NOTE}"),
            ([{"type": "response.output_text.delta", "delta": partial}], f"{partial}\n\n{ANSWER_CUT_NOTE}"),
            ([terminal("response.incomplete")], ANSWER_CUT_NOTE),
        )
        with patch("openai.OpenAI") as sdk, patch("bridge.bridge.sdk_http_client"):
            backend = OpenAIBackend("model")
            stream = sdk.return_value.responses.with_streaming_response.create
            for events, expected in cases:
                with self.subTest(events=events):
                    backend.reset()
                    wire = [f"data: {json.dumps(event)}\n\n".encode("utf-8") for event in events]
                    stream.return_value = nullcontext(Mock(iter_bytes=Mock(return_value=iter(wire))))
                    self.assertEqual(backend.answer("Question"), expected)
                    self.assertEqual(backend.messages[-1], {"role": "assistant", "content": expected})
            backend.reset()
            stream.return_value = nullcontext(Mock(iter_bytes=Mock(return_value=iter(()))))
            with self.assertRaisesRegex(ChatGPTError, "stream ended before completion"):
                backend.answer("Question")
            self.assertEqual(backend.messages, [])

    def test_backend_choices_and_windows_default_helper(self):
        import contextlib
        import io
        from bridge.navnet_bridge import parse_args

        for name in ("echo", "openai", "chatgpt"):
            self.assertEqual(parse_args(["--backend", name]).backend, name)
        self.assertEqual(parse_args([]).helper, "java")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parse_args(["--backend", "unsupported"])

    def test_the_key_is_picked_up_without_a_restart(self):
        import os, tempfile
        from pathlib import Path
        from unittest import mock
        from bridge.bridge import SetupNeeded, SetupNeededBackend

        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / "env"
            env.write_text("TEST_API_KEY=abc -p ~/x && printf y\n")   # a pasted command
            built = []

            class Real:
                supports_tools = True

                def complete(self, messages, effort=None):
                    return "real answer"

            with mock.patch.dict(os.environ, {"NSPIREAI_ENV": str(env), "TEST_API_KEY": ""}):
                backend = SetupNeededBackend("missing", "TEST_API_KEY",
                                             lambda: built.append(1) or Real())
                with self.assertRaises(SetupNeeded):
                    backend.complete([{"role": "user", "content": "hi"}])
                self.assertFalse(backend.supports_tools)
                env.write_text("# comment\nexport TEST_API_KEY='sk-good'\n")
                self.assertEqual(backend.complete([{"role": "user", "content": "hi"}]), "real answer")
                self.assertEqual(os.environ["TEST_API_KEY"], "sk-good")
                self.assertTrue(backend.supports_tools)
                backend.complete([{"role": "user", "content": "again"}])
                self.assertEqual(built, [1])


if __name__ == "__main__":
    unittest.main()
