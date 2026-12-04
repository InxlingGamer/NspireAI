"""Responses streaming using only the selected ChatGPT OAuth grant."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .bridge import CALCULATOR_SYSTEM_PROMPT, MAX_TOOL_ROUNDS, env_file_path, read_env_file
from .chatgpt_auth import (ChatGPTAuth, ChatGPTError, ChatGPTUsageLimit, CredentialsBusy, DIRECT_SCOPE, HTTP,
                           RESOURCE, Reply, SIGNIN, log_error)
from .http_limits import ResponseLimitError, bounded_body_chunks
from .model_limits import AnswerBudget, MAX_ANSWER_CHARS
from .usage import RATE_LIMITS_EVENT, UsageTracker, UsageUnavailable

USAGE_LIMIT_PAUSE_SECONDS = 60
USAGE_FILE = "usage.json"
MAX_SSE_EVENT_BYTES = 1024 * 1024
TEXT_DELTA_EVENTS = ("response.output_text.delta", "response.refusal.delta")
FINAL_TEXT_FIELDS = {"output_text": "text", "refusal": "refusal"}
READ_TIMEOUT_SETTING = "CHATGPT_READ_TIMEOUT_SECONDS"
DEFAULT_READ_TIMEOUT_SECONDS = 180.0
log = logging.getLogger(__name__)
_LINE_BREAK = re.compile(rb"[\r\n]")


def read_timeout_setting() -> float:
    raw = os.environ.get(READ_TIMEOUT_SETTING, "")
    if not raw.strip():
        return DEFAULT_READ_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0:
        log.warning("%s must be a positive number of seconds; using %s",
                    READ_TIMEOUT_SETTING, DEFAULT_READ_TIMEOUT_SECONDS)
        return DEFAULT_READ_TIMEOUT_SECONDS
    return value


class InferenceHTTP(HTTP):
    def __init__(self, timeout=45):
        super().__init__(timeout)
        try:
            import httpx
        except ImportError:
            import httpx2 as httpx
        # Reasoning can stay silent for over a minute before the first text.
        read = max(timeout, read_timeout_setting())
        self.client = httpx.Client(timeout=httpx.Timeout(timeout, read=read), follow_redirects=False)

    @contextmanager
    def stream(self, body, token):
        try:
            with self.client.stream("POST", RESOURCE + "/responses", json=body,
                    headers={"Authorization": "Bearer " + token,
                             "Content-Type": "application/json",
                             "Accept-Encoding": "identity"}) as response:
                chunks = bounded_body_chunks(response, response.iter_bytes())
                if response.status_code != 200:
                    try:
                        payload = json.loads(b"".join(chunks))
                    except (ValueError, RecursionError):
                        payload = {}
                    yield Reply(response.status_code, payload, response.headers), ()
                else:
                    yield response, sse_events(sse_lines(chunks))
        except ChatGPTError:
            raise
        except ResponseLimitError as exc:
            raise ChatGPTError(str(exc)) from None
        except Exception:
            raise ChatGPTError("ChatGPT stream interrupted; try again later.") from None


def _event_int(text):
    """Python refuses to decode integers over 4300 digits, which would fail the
    whole stream; a long one becomes a float (or inf) that validators reject."""
    return int(text) if len(text) <= 64 else float(text)


def sse_lines(chunks):
    """Split raw chunks without buffering an unlimited unterminated line."""
    pending = bytearray()
    after_cr = False
    for chunk in chunks:
        start = 0
        for delimiter in _LINE_BREAK.finditer(chunk):
            end = delimiter.start()
            if after_cr and end == start and chunk[end] == 10:
                after_cr = False
                start = end + 1
                continue
            if len(pending) + end - start > MAX_SSE_EVENT_BYTES:
                raise ChatGPTError("ChatGPT stream event was too large.")
            pending.extend(memoryview(chunk)[start:end])
            yield bytes(pending)
            pending.clear()
            after_cr = chunk[end] == 13
            start = end + 1
        if start < len(chunk):
            after_cr = False
            if len(pending) + len(chunk) - start > MAX_SSE_EVENT_BYTES:
                raise ChatGPTError("ChatGPT stream event was too large.")
            pending.extend(memoryview(chunk)[start:])


def sse_events(lines):
    """An SSE event ends at a blank line; comments and unrelated fields are ignored."""
    data = []
    size = 0
    for line in lines:
        size += len(line if isinstance(line, bytes) else line.encode("utf-8")) + 1
        if size > MAX_SSE_EVENT_BYTES:
            raise ChatGPTError("ChatGPT stream event was too large.")
        if isinstance(line, bytes):
            line = line.decode("utf-8")
        if line == "":
            size = 0
            if data:
                raw = "\n".join(data)
                data = []
                if raw != "[DONE]":
                    try:
                        event = json.loads(raw, parse_int=_event_int)
                        if not isinstance(event, dict):
                            raise ValueError("expected an event object")
                        yield event
                    except (ValueError, TypeError, RecursionError):
                        raise ChatGPTError("ChatGPT returned an invalid stream.") from None
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
    # A partial SSE frame is not a terminal response.completed event.


NO_RETRY = {"subscription_sharing_user_not_eligible", "subscription_sharing_usage_limit_exceeded",
            "subscription_sharing_route_not_supported", "subscription_sharing_invalid_user",
            "chatpass_v2_scope_not_authorized", "chatpass_v2_invalid_authorization_context"}


class ChatGPTPlanBackend:
    supports_tools = True
    supports_effort = True
    supports_chat_binding = True

    def __init__(self, timeout=45, auth=None, http=None, sleep=time.sleep, on_delta=None,
                 clock=time.monotonic, wall_clock=time.time, usage=None, save_usage=False):
        self.auth = auth if auth is not None else ChatGPTAuth(timeout=timeout)
        self.http = http if http is not None else InferenceHTTP(timeout)
        self.sleep, self.on_delta = sleep, on_delta
        self.messages = []
        self._account = None
        self._models = None
        self._no_reasoning = set()
        self.model = None
        self.clock, self.wall_clock = clock, wall_clock
        self.usage_limit_at = None
        self._usage_limit_until = None
        self._answer_lock = threading.Lock()
        if usage is None:
            # Only the bridge saves reports (in <home>/cache, next to the credentials'
            # folder), so one process writes the file; other users keep them in memory.
            home = getattr(getattr(self.auth, "store", None), "home", None)
            path = home.parent / "cache" / USAGE_FILE if save_usage and isinstance(home, Path) else None
            usage = UsageTracker(path, clock=wall_clock)
        self.usage = usage

    def _check_usage_limit(self):
        if self._usage_limit_until is not None and self.clock() < self._usage_limit_until:
            raise ChatGPTUsageLimit()

    def _raise_usage_limit(self, account):
        self._usage_limit_until = self.clock() + USAGE_LIMIT_PAUSE_SECONDS
        self.usage_limit_at = self.wall_clock()
        self.usage.note_limit(UsageTracker.account_key(*account))
        raise ChatGPTUsageLimit()

    def reset(self):
        self.messages.clear()

    def _credentials(self):
        record = self.auth.credentials()
        account = (record["client_id"], record["subject"])
        if account != self._account:
            self._account, self._models = account, None
            self._no_reasoning.clear()
        self.usage.set_account(UsageTracker.account_key(*account))
        return record

    def usage_state(self):
        """(snapshot, limit time) for the signed-in account, or None when signed out.
        Reads only the local credential file and never waits for it: the page host
        calls this under its lock, and a token refresh or sign-in can hold the
        credential lock for a long time."""
        store = self.auth.store
        if not store.has_saved_account():
            return None
        try:
            with store.locked(timeout=0, prepare=False):
                record = store.load()
        except CredentialsBusy:
            raise UsageUnavailable("Sign-in is busy on the PC. Try again in a moment.") from None
        client_id, subject = record.get("client_id"), record.get("subject")
        if not record.get("refresh_token") or not isinstance(client_id, str) or not isinstance(subject, str):
            return None
        if DIRECT_SCOPE not in record.get("scopes", []):
            raise UsageUnavailable("ChatGPT plan use isn't enabled. " + SIGNIN)
        return self.usage.state_for(UsageTracker.account_key(client_id, subject))

    @staticmethod
    def _message(status, error):
        code, param = error.get("code", ""), error.get("param", "")
        if code == "subscription_sharing_user_not_eligible":
            return "This ChatGPT account can't use its plan here"
        if code == "subscription_sharing_usage_limit_exceeded":
            return str(ChatGPTUsageLimit())
        if code == "subscription_sharing_unsupported_capability":
            clean = "".join(c for c in str(param)[:55] if c.isascii() and (c.isalnum() or c in "_.-"))
            return "ChatGPT unsupported capability: " + (clean or "request")
        if code in NO_RETRY:
            return "ChatGPT rejected the request: " + code
        if status == 401:
            return "ChatGPT sign-in was rejected; sign in again on the PC"
        if status == 403:
            detail = error.get("message") or error.get("code") or "check the PC log"
            detail = str(detail).encode("ascii", "replace").decode("ascii")
            detail = " ".join(detail.split())[:50]
            return "ChatGPT region or policy restriction: " + detail
        if status == 503:
            return "ChatGPT is temporarily unavailable; try again later."
        if code == "incomplete_response":
            return "ChatGPT response was incomplete; try again."
        if status == 200:
            return "ChatGPT response failed; check the PC log."
        return "ChatGPT request failed (HTTP " + str(status) + "); check the PC log."

    def _get_models(self, record, budget=None):
        self._check_usage_limit()
        account = (record["client_id"], record["subject"])
        refreshed = False
        for retry in range(3):
            if budget is not None:
                budget.check_request()
            response = self.http.get(RESOURCE + "/models",
                                    headers={"Authorization": "Bearer " + record["access_token"]})
            if response.status_code == 200:
                return [dict(slug=m["slug"], display_name=m.get("display_name", m["slug"]))
                        for m in response.json().get("models", []) if m.get("visibility") == "list"]
            error = log_error(response, tuple(record.get(k) for k in ("access_token", "refresh_token", "id_token")))
            if error.get("code") == "subscription_sharing_usage_limit_exceeded":
                self._raise_usage_limit(account)
            if error.get("code") in NO_RETRY:
                break
            if response.status_code == 401 and not refreshed:
                if budget is not None:
                    budget.check_request()
                record = self.auth.credentials(force=True, rejected_token=record["access_token"],
                                               expected_account=account)
                refreshed = True
                continue
            if response.status_code == 503 and retry < 2:
                self.sleep((2, 5)[retry])
                if budget is not None:
                    budget.check_request()
                record = self.auth.credentials(expected_account=account)
                continue
            break
        raise ChatGPTError(self._message(response.status_code, error))

    def list_models(self):
        self._check_usage_limit()
        return self._list_models(self._credentials())

    def _list_models(self, record, budget=None):
        if self._models is None:
            self._models = self._get_models(record, budget)
        return list(self._models)

    def _request(self, body, budget, account):
        self._check_usage_limit()
        usage_key = UsageTracker.account_key(*account)
        refreshed, retries, dropped = False, 0, False
        while True:
            budget.check_request()
            record = self.auth.credentials(expected_account=account)
            budget.check_request()
            with self.http.stream(body, record["access_token"]) as (response, events):
                status = response.status_code
                self.usage.note_headers(getattr(response, "headers", None) or {}, usage_key, response)
                if status != 200:
                    error = log_error(response, tuple(record.get(k) for k in ("access_token", "refresh_token", "id_token")))
                else:
                    chunks, output = [], []
                    error = None
                    for event in events:
                        budget.check()
                        kind = event.get("type")
                        if kind in TEXT_DELTA_EVENTS:
                            delta = event.get("delta", "")
                            if not isinstance(delta, str):
                                raise ChatGPTError("ChatGPT returned an invalid stream.")
                            if not delta:
                                continue
                            chunks.append(budget.add(delta))
                            if self.on_delta is not None:
                                self.on_delta(delta)
                        elif kind == RATE_LIMITS_EVENT:
                            self.usage.note_event(event, usage_key, response)
                        elif kind == "response.completed":
                            output = event.get("response", {}).get("output", [])
                            # The terminal event repeats the streamed answer.
                            # Check its size independently without charging it twice.
                            final = [part.get(FINAL_TEXT_FIELDS[part["type"]], "") for item in output
                                     if item.get("type") == "message" for part in item.get("content", [])
                                     if part.get("type") in FINAL_TEXT_FIELDS]
                            if sum(map(len, final)) > MAX_ANSWER_CHARS:
                                raise ChatGPTError("ChatGPT answer was too long")
                            return "".join(final if any(final) else chunks), output
                        elif kind in ("response.failed", "response.incomplete", "error"):
                            payload = event.get("response", event)
                            error = payload.get("error") or {"code": "incomplete_response"}
                            if not isinstance(error, dict):
                                error = {"code": "stream_error"}
                            code = error.get("code", "")
                            status = 503 if code in ("subscription_sharing_usage_unavailable",
                                "subscription_sharing_user_unavailable") else response.status_code
                            diagnostic = log_error(Reply(response.status_code, event, response.headers),
                                tuple(record.get(k) for k in ("access_token", "refresh_token", "id_token")))
                            if diagnostic.get("code"):
                                error = diagnostic
                            break
                    if error is None:
                        raise ChatGPTError("ChatGPT stream ended before completion; try again.")
            code, param = error.get("code"), error.get("param")
            if code == "subscription_sharing_usage_limit_exceeded":
                self._raise_usage_limit(account)
            if code in NO_RETRY:
                raise ChatGPTError(self._message(status, error))
            if (code == "subscription_sharing_unsupported_capability" and
                    str(param).split(".")[0] == "reasoning" and "reasoning" in body and not dropped):
                body.pop("reasoning")
                self._no_reasoning.add(body["model"])
                dropped = True
                continue
            if status == 401 and not refreshed:
                budget.check_request()
                self.auth.credentials(force=True, rejected_token=record["access_token"], expected_account=account)
                refreshed = True
                continue
            if status == 503 and retries < 2:
                self.sleep((2, 5)[retries])
                retries += 1
                continue
            raise ChatGPTError(self._message(status, error))

    def complete(self, messages, effort=None, tools=None, progress=None, *, chat_exists=None, budget=None):
        budget = budget or AnswerBudget(self.clock, chat_exists=chat_exists)
        return budget.run(self._answer_lock, self._complete, messages, effort, tools, progress, budget)

    def _complete(self, messages, effort, tools, progress, budget):
        self._check_usage_limit()
        budget.check_request()
        record = self._credentials()
        account = (record["client_id"], record["subject"])
        models = self._list_models(record, budget)
        budget.check()
        if not models:
            raise ChatGPTError("No ChatGPT plan models are available for this account.")
        selected = os.environ.get("CHATGPT_MODEL") or read_env_file(env_file_path()).get("CHATGPT_MODEL")
        self.model = next((m["slug"] for m in models if m["slug"] == selected), models[0]["slug"])
        body = dict(model=self.model, store=False, stream=True,
                    input=[dict(role=m["role"], content=m["content"]) for m in messages
                           if m["role"] in ("user", "assistant")])
        instructions = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if instructions:
            body["instructions"] = instructions
        if effort not in ("low", "high", "max"):
            # The page opens at "off" every time, so "off" (and no tag) means
            # the PC default: CHATGPT_REASONING = off|low|high, default high.
            effort = (os.environ.get("CHATGPT_REASONING")
                      or read_env_file(env_file_path()).get("CHATGPT_REASONING") or "high").strip().lower()
        if effort in ("low", "high", "max") and self.model not in self._no_reasoning:
            body["reasoning"] = {"effort": "low" if effort == "low" else "high"}
        if tools is not None:
            from .webtools import prepare_tool_batch, tool_result, tool_specs
            body["tools"] = [dict(type="function", **spec["function"]) for spec in tool_specs()]
        for round_number in range(MAX_TOOL_ROUNDS + 1):
            if tools is not None and round_number == MAX_TOOL_ROUNDS:
                body["tool_choice"] = "none"
            answer, output = self._request(body, budget, account)
            if not any(item.get("type") == "function_call" for item in output):
                self.usage_limit_at = self._usage_limit_until = None
                return answer.strip()
            if tools is None or round_number == MAX_TOOL_ROUNDS:
                raise ChatGPTError("ChatGPT exceeded the web tool limit.")
            # With store:false nothing is kept server-side, so output items
            # (reasoning, ids) cannot be referenced again; resend the calls only.
            batch = prepare_tool_batch((item["call_id"], item["name"], item.get("arguments"))
                                       for item in output if item.get("type") == "function_call")
            body["input"].extend(dict(type="function_call", call_id=call_id, name=name, arguments=arguments)
                                 for call_id, name, arguments, _ in batch)
            for call_id, name, arguments, error in batch:
                body["input"].append(dict(type="function_call_output", call_id=call_id,
                                          output=tool_result(tools, name, arguments, error, progress, budget)))
        raise ChatGPTError("ChatGPT exceeded the web tool limit.")

    def answer(self, prompt, effort=None):
        self.messages.append({"role": "user", "content": prompt})
        try:
            answer = self.complete([{"role": "system", "content": CALCULATOR_SYSTEM_PROMPT}] +
                                   self.messages, effort=effort)
        except Exception:
            self.messages.pop()
            raise
        self.messages.append({"role": "assistant", "content": answer})
        return answer
