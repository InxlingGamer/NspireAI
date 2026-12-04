from __future__ import annotations

from .hostconfig import default_home

import json
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .localfiles import MAX_ENV_BYTES, read_bytes, warn_bad_file
from .model_limits import AnswerBudget, MAX_ANSWER_CHARS
from .http_limits import sdk_http_client

DEFAULT_OPENAI_MODEL = "gpt-5"
ANSWER_CUT_NOTE = "[answer cut off]"

log = logging.getLogger(__name__)


ECHO_DEMO = """\
## 二次方程 demo
方程 $ax^2+bx+c=0$ 的解为

$$x=\\frac{-b\\pm\\sqrt{b^2-4ac}}{2a}$$

- 判别式 $\\Delta=b^2-4ac$
- **积分** $\\int_0^1 x^2\\,dx=\\frac{1}{3}$，求和 $\\sum_{k=1}^{n}k=\\frac{n(n+1)}{2}$

English text wraps too, and `inline code` stays monospaced.
"""


MAX_TOOL_ROUNDS = 5     # requests that may call tools, for one question


class EchoBackend:
    supports_tools = True   # "search <words>" and "open <url>" exercise the web tools

    def answer(self, prompt: str) -> str:
        return f"Mac received: {prompt}"

    def complete(self, messages: list[dict], effort: Optional[str] = None, tools=None,
                 progress=None) -> str:
        """Stateless form used by the page host; "demo" returns rich sample text."""
        last = messages[-1]["content"] if messages else ""
        if last.strip().lower() == "demo":
            return ECHO_DEMO
        verb, _, rest = last.strip().partition(" ")
        call = {"search": ("web_search", "query"), "open": ("open_url", "url")}.get(verb.lower())
        if tools is not None and call and rest.strip():
            arguments = json.dumps({call[1]: rest.strip()})
            if progress is not None:
                progress(tools.describe(call[0], arguments))
            return "```\n" + tools.call(call[0], arguments) + "\n```"
        turns = sum(1 for m in messages if m["role"] == "user")
        material = next((m["content"] for m in messages
                       if m["role"] == "system" and "<context_material>" in m["content"]), None)
        if material is not None:
            return f"Echo (turn {turns}, think {effort or 'default'}, context pack {len(material)} chars): {last}"
        return f"Echo (turn {turns}, think {effort or 'default'}): {last}"

    def reset(self) -> None:
        pass


class OpenAIBackend:
    supports_chat_binding = True

    def __init__(self, model: str, api_key: Optional[str] = None, base_url: Optional[str] = None, timeout: float = 45.0):
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "OpenAI backend requires the official SDK: python3 -m pip install -r bridge/requirements.txt"
            ) from exc
        kwargs = {}
        if api_key:
            kwargs["api_key"] = api_key
        if base_url:
            kwargs["base_url"] = base_url
        kwargs["timeout"] = timeout
        self.client = OpenAI(**kwargs, http_client=sdk_http_client(follow_redirects=False))
        self.model = model
        self.messages: list[dict[str, str]] = []
        self._answer_lock = threading.Lock()

    def reset(self) -> None:
        self.messages.clear()

    def answer(self, prompt: str) -> str:
        self.messages.append({"role": "user", "content": prompt})
        try:
            answer = self.complete(list(self.messages))
        except Exception:
            # Keep the failed user turn out of the next retry's context.
            self.messages.pop()
            raise
        self.messages.append({"role": "assistant", "content": answer})
        return answer

    def complete(self, messages: list[dict], effort: Optional[str] = None, tools=None,
                 progress=None, *, chat_exists=None, budget=None) -> str:
        """Complete the page host's prepared messages without changing legacy history."""
        budget = budget or AnswerBudget(chat_exists=chat_exists)
        return budget.run(self._answer_lock, self._response, messages, budget)

    def _response(self, messages, budget):
        from openai import APIStatusError

        from .chatgpt_auth import ChatGPTError
        from .chatgpt_backend import sse_events, sse_lines

        chunks = []
        incomplete = True
        try:
            budget.check_request()
            with self.client.responses.with_streaming_response.create(
                    model=self.model, input=messages, store=False, stream=True) as response:
                for event in sse_events(sse_lines(response.iter_bytes())):
                    budget.check()
                    kind = event.get("type")
                    if kind in ("response.output_text.delta", "response.refusal.delta"):
                        delta = event.get("delta", "")
                        if not isinstance(delta, str):
                            raise ChatGPTError("ChatGPT returned an invalid stream.")
                        if delta:
                            chunks.append(budget.add(delta))
                    elif kind in ("response.completed", "response.incomplete"):
                        fields = {"output_text": "text", "refusal": "refusal"}
                        final = [part.get(fields[part["type"]], "")
                                 for item in event.get("response", {}).get("output", [])
                                 if item.get("type") == "message"
                                 for part in item.get("content", []) if part.get("type") in fields]
                        if sum(map(len, final)) > MAX_ANSWER_CHARS:
                            raise ChatGPTError("ChatGPT answer was too long")
                        chunks = final if any(final) else chunks
                        incomplete = kind == "response.incomplete"
                        break
                    elif kind in ("response.failed", "error"):
                        raise ChatGPTError("ChatGPT response failed; check the PC log.")
                else:
                    if not chunks:
                        raise ChatGPTError("ChatGPT stream ended before completion; try again.")
        except APIStatusError as exc:
            if 300 <= exc.status_code < 400:
                raise ChatGPTError(f"The OpenAI API returned an HTTP redirect ({exc.status_code}).") from None
            raise
        answer = "".join(chunks)
        if incomplete:
            suffix = f"\n\n{ANSWER_CUT_NOTE}"
            answer = answer[:MAX_ANSWER_CHARS - len(suffix)].rstrip()
            return answer + suffix if answer else ANSWER_CUT_NOTE
        return answer


THINK_PREFIX = "#think:"


def split_think_prefix(prompt: str) -> tuple[Optional[str], str]:
    """The page prefixes requests with "#think:<off|low|high|max> "."""
    if prompt.startswith(THINK_PREFIX):
        head, _, rest = prompt[len(THINK_PREFIX):].partition(" ")
        if head in ("off", "low", "high", "max"):
            return head, rest
    return None, prompt


# The calculator page shows 53 columns and keeps about 3 KB of an answer, so
# the model is asked for short plain-text replies.
CALCULATOR_SYSTEM_PROMPT = (
    "You are answering on a TI-Nspire CX II calculator screen: 53 characters "
    "wide, plain ASCII only, no Markdown, no tables, no code fences. Keep "
    "answers short (a few sentences); use short lines."
)


class ChatCompletionsBackend:
    """OpenAI-compatible chat-completions backend."""

    supports_effort = True
    supports_tools = True
    supports_chat_binding = True

    def __init__(self, model: str, api_key: Optional[str], base_url: Optional[str], timeout: float = 45.0):
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError(
                "chat backend requires the OpenAI SDK: python3 -m pip install -r bridge/requirements.txt"
            ) from exc
        kwargs = {"timeout": timeout}
        if api_key:
            kwargs["api_key"] = api_key
        if base_url:
            kwargs["base_url"] = base_url
        self.client = OpenAI(**kwargs, http_client=sdk_http_client())
        self.model = model
        self.messages: list[dict[str, str]] = []
        self._answer_lock = threading.Lock()
        self.clock = time.monotonic

    def reset(self) -> None:
        self.messages.clear()

    @staticmethod
    def _effort_kwargs(effort: Optional[str]) -> dict:
        if effort == "off":
            return {"extra_body": {"thinking": {"type": "disabled"}}}
        if effort in ("low", "high", "max"):
            return {"reasoning_effort": effort,
                    "extra_body": {"thinking": {"type": "enabled"}}}
        return {}

    def complete(self, messages: list[dict], effort: Optional[str] = None, tools=None,
                 progress=None, *, chat_exists=None, budget=None) -> str:
        """Stateless completion: the caller (page host) owns the history.

        `tools` is a session of bridge/webtools.py: the model may search the
        web and read pages before it answers; `progress(note)` is told what
        it looks up.
        """
        budget = budget or AnswerBudget(self.clock, chat_exists=chat_exists)
        return budget.run(self._answer_lock, self._complete, messages, effort, tools, progress, budget)

    def _complete(self, messages, effort, tools, progress, budget):
        options = dict(
            model=self.model,
            max_tokens=int(os.environ.get("NSPIREAI_MAX_TOKENS", "1500")),
            **self._effort_kwargs(effort),
        )
        if tools is None:
            budget.check_request()
            response = self.client.chat.completions.create(messages=messages, **options)
            return budget.add(response.choices[0].message.content or "").strip()

        from .webtools import prepare_tool_batch, tool_result, tool_specs

        specs = tool_specs()
        conversation = list(messages)
        for round_number in range(MAX_TOOL_ROUNDS + 1):
            budget.check_request()
            last = round_number == MAX_TOOL_ROUNDS
            response = self.client.chat.completions.create(
                messages=conversation, tools=specs,
                tool_choice="none" if last else "auto", **options)
            message = response.choices[0].message
            content = budget.add(message.content or "")
            calls = [] if last else (getattr(message, "tool_calls", None) or [])
            if not calls:
                return content.strip()
            batch = prepare_tool_batch((call.id, call.function.name, call.function.arguments)
                                       for call in calls)
            conversation.append(self._assistant_turn(message, batch))
            for call_id, name, arguments, error in batch:
                conversation.append({"role": "tool", "tool_call_id": call_id,
                                     "content": tool_result(tools, name, arguments, error, progress, budget)})
        return ""

    @staticmethod
    def _assistant_turn(message, calls) -> dict:
        """The model's tool request as it has to be sent back."""
        turn = {
            "role": "assistant",
            "content": message.content or "",
            "tool_calls": [{"id": call_id, "type": "function",
                            "function": {"name": name, "arguments": arguments}}
                           for call_id, name, arguments, _ in calls],
        }
        # Preserve optional reasoning returned by compatible providers in tool rounds.
        reasoning = getattr(message, "reasoning_content", None)
        if reasoning is not None:
            turn["reasoning_content"] = reasoning
        return turn

    def answer(self, prompt: str, effort: Optional[str] = None) -> str:
        """`effort` is off/low/high/max from the calculator page (None = model default)."""
        self.messages.append({"role": "user", "content": prompt})
        kwargs = self._effort_kwargs(effort)
        try:
            budget = AnswerBudget(self.clock)
            response = budget.run(self._answer_lock, lambda: self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": CALCULATOR_SYSTEM_PROMPT}] + self.messages,
                max_tokens=600,
                **kwargs,
            ))
            answer = budget.add(response.choices[0].message.content or "").strip()
        except Exception:
            self.messages.pop()
            raise
        self.messages.append({"role": "assistant", "content": answer})
        return answer


class SetupNeeded(RuntimeError):
    """The backend cannot answer until the user fixes the configuration;
    the message (Markdown) says how.  It is shown, never stored as an answer."""


ENV_LINE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
INVALID_ENV_VALUE = re.compile(r"[\x00\ud800-\udfff]")


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE data without executing it. Quoted values keep spaces.

    Extra instructions use a JSON string to preserve newlines in one env line.
    Other values retain the existing literal quote/whitespace rules.
    """
    values: dict[str, str] = {}
    try:
        lines = read_bytes(path, MAX_ENV_BYTES).decode("utf-8", "surrogateescape").split("\n")
    except FileNotFoundError:
        return values
    except (OSError, ValueError):
        warn_bad_file(log, path)
        return values
    for line in lines:
        line = line.strip()
        match = ENV_LINE.match(line)
        if not match or line.startswith("#"):
            continue
        key, value = match.group(1), match.group(2)
        if key == "NSPIREAI_EXTRA_PROMPT" and value.startswith('"'):
            try:
                decoded = json.loads(value)
            except (ValueError, TypeError, RecursionError):
                pass  # also accept ordinary quoted values, like the other settings
            else:
                if isinstance(decoded, str):
                    if INVALID_ENV_VALUE.search(decoded):
                        warn_bad_file(log, path)
                    else:
                        values[key] = decoded
                    continue
        if INVALID_ENV_VALUE.search(value):
            warn_bad_file(log, path)
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif any(char.isspace() for char in value):
            continue
        values[key] = value
    return values


def env_file_path() -> Path:
    return Path(os.environ.get("NSPIREAI_ENV", str(default_home() / "env")))


class SetupNeededBackend:
    """Stands in while the backend cannot be built (a missing API key).

    Every question first re-reads the env file; once it holds what was
    missing, the real backend is built and answers from then on.  Until
    then the calculator is told what is missing (SetupNeeded), instead of
    waiting for a bridge that never started."""

    supports_chat_binding = True

    def __init__(self, message: str, key: str = "", build=None):
        self.message = message
        self.key = key
        self.build = build
        self.real = None
        print(f"backend not configured: {message}", file=sys.stderr, flush=True)

    @property
    def supports_tools(self) -> bool:
        return getattr(self.real, "supports_tools", False)

    def _ready(self):
        if self.real is None and self.key and self.build is not None:
            value = read_env_file(env_file_path()).get(self.key, "").strip()
            if value:
                os.environ[self.key] = value
                self.real = self.build()
                print(f"{self.key} found; backend ready", file=sys.stderr, flush=True)
        return self.real

    def answer(self, prompt: str) -> str:
        real = self._ready()
        return real.answer(prompt) if real is not None else self.message

    def complete(self, messages: list[dict], effort: Optional[str] = None, tools=None,
                 progress=None, *, chat_exists=None, budget=None) -> str:
        real = self._ready()
        if real is None:
            raise SetupNeeded(self.message)
        options = dict(effort=effort)
        if tools is not None:
            options.update(tools=tools, progress=progress)
        if getattr(real, "supports_chat_binding", False) is True:
            if budget is None:
                options["chat_exists"] = chat_exists
            else:
                options["budget"] = budget
        return real.complete(messages, **options)

    def reset(self) -> None:
        if self.real is not None:
            self.real.reset()


def make_backend(name: str, model: str, api_key: Optional[str], base_url: Optional[str], timeout: float):
    if name == "chatgpt":
        from .chatgpt_backend import ChatGPTPlanBackend
        return ChatGPTPlanBackend(timeout=timeout, save_usage=True)
    if name == "echo":
        return EchoBackend()
    return OpenAIBackend(model=model, api_key=api_key, base_url=base_url, timeout=timeout)
