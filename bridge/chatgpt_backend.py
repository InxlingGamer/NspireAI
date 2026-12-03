"""Responses streaming using only the selected ChatGPT OAuth grant."""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager

from .bridge import CALCULATOR_SYSTEM_PROMPT, MAX_TOOL_ROUNDS, env_file_path, read_env_file
from .chatgpt_auth import ChatGPTAuth, ChatGPTError, ChatGPTUsageLimit, HTTP, RESOURCE, Reply, log_error

USAGE_LIMIT_PAUSE_SECONDS = 60


class InferenceHTTP(HTTP):
    def __init__(self, timeout=45):
        super().__init__(timeout)
        try:
            import httpx
        except ImportError:
            self.client = None
        else:
            # Reasoning can stay silent for over a minute before the first
            # text; the page itself gives up after 240 s.
            read = max(timeout, float(os.environ.get("CHATGPT_READ_TIMEOUT_SECONDS", "180")))
            self.client = httpx.Client(timeout=httpx.Timeout(timeout, read=read), follow_redirects=False)

    @contextmanager
    def stream(self, body, token):
        if self.client is not None:
            try:
                with self.client.stream("POST", RESOURCE + "/responses", json=body,
                        headers={"Authorization": "Bearer " + token,
                                 "Content-Type": "application/json"}) as response:
                    if response.status_code != 200:
                        response.read()
                        yield response, ()
                    else:
                        yield response, sse_events(response.iter_lines())
            except ChatGPTError:
                raise
            except Exception:
                raise ChatGPTError("ChatGPT stream interrupted; try again later.") from None
        else:
            # The installed SDK may depend on httpx2 rather than importable httpx.
            from openai import OpenAI, APIStatusError
            with OpenAI(api_key=token, base_url=RESOURCE, max_retries=0,
                        timeout=self.timeout) as client:
                try:
                    with client.responses.with_streaming_response.create(**body) as response:
                        yield response, sse_events(response.iter_lines())
                except APIStatusError as exc:
                    try:
                        payload = exc.response.json()
                    except ValueError:
                        payload = {"error": {"message": "[non-JSON body omitted]"}}
                    yield Reply(exc.status_code, payload, exc.response.headers), ()
                    return
                except ChatGPTError:
                    raise
                except Exception:
                    raise ChatGPTError("ChatGPT stream interrupted; try again later.") from None


def sse_events(lines):
    """An SSE event ends at a blank line; comments and unrelated fields are ignored."""
    data = []
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8")
        if line == "":
            if data:
                raw = "\n".join(data)
                data = []
                if raw != "[DONE]":
                    try:
                        yield json.loads(raw)
                    except ValueError:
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

    def __init__(self, timeout=45, auth=None, http=None, sleep=time.sleep, on_delta=None,
                 clock=time.monotonic, wall_clock=time.time):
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

    def _check_usage_limit(self):
        if self._usage_limit_until is not None and self.clock() < self._usage_limit_until:
            raise ChatGPTUsageLimit()

    def _raise_usage_limit(self):
        self._usage_limit_until = self.clock() + USAGE_LIMIT_PAUSE_SECONDS
        self.usage_limit_at = self.wall_clock()
        raise ChatGPTUsageLimit()

    def reset(self):
        self.messages.clear()

    def _credentials(self):
        record = self.auth.credentials()
        account = (record["client_id"], record["subject"])
        if account != self._account:
            self._account, self._models = account, None
            self._no_reasoning.clear()
        return record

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

    def _get_models(self, record):
        self._check_usage_limit()
        refreshed = False
        for retry in range(3):
            response = self.http.get(RESOURCE + "/models",
                                    headers={"Authorization": "Bearer " + record["access_token"]})
            if response.status_code == 200:
                return [dict(slug=m["slug"], display_name=m.get("display_name", m["slug"]))
                        for m in response.json().get("models", []) if m.get("visibility") == "list"]
            error = log_error(response, tuple(record.get(k) for k in ("access_token", "refresh_token", "id_token")))
            if error.get("code") == "subscription_sharing_usage_limit_exceeded":
                self._raise_usage_limit()
            if error.get("code") in NO_RETRY:
                break
            if response.status_code == 401 and not refreshed:
                record = self.auth.credentials(force=True, rejected_token=record["access_token"])
                refreshed = True
                continue
            if response.status_code == 503 and retry < 2:
                self.sleep((2, 5)[retry])
                continue
            break
        raise ChatGPTError(self._message(response.status_code, error))

    def list_models(self):
        self._check_usage_limit()
        record = self._credentials()
        if self._models is None:
            self._models = self._get_models(record)
        return list(self._models)

    def _request(self, body):
        self._check_usage_limit()
        refreshed, retries, dropped = False, 0, False
        while True:
            record = self._credentials()
            with self.http.stream(body, record["access_token"]) as (response, events):
                status = response.status_code
                if status != 200:
                    error = log_error(response, tuple(record.get(k) for k in ("access_token", "refresh_token", "id_token")))
                else:
                    chunks, output = [], []
                    error = None
                    for event in events:
                        kind = event.get("type")
                        if kind == "response.output_text.delta":
                            delta = event.get("delta", "")
                            chunks.append(delta)
                            if self.on_delta is not None:
                                self.on_delta(delta)
                        elif kind == "response.completed":
                            output = event.get("response", {}).get("output", [])
                            return "".join(chunks), output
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
                self._raise_usage_limit()
            if code in NO_RETRY:
                raise ChatGPTError(self._message(status, error))
            if (code == "subscription_sharing_unsupported_capability" and
                    str(param).split(".")[0] == "reasoning" and "reasoning" in body and not dropped):
                body.pop("reasoning")
                self._no_reasoning.add(body["model"])
                dropped = True
                continue
            if status == 401 and not refreshed:
                self.auth.credentials(force=True, rejected_token=record["access_token"])
                refreshed = True
                continue
            if status == 503 and retries < 2:
                self.sleep((2, 5)[retries])
                retries += 1
                continue
            raise ChatGPTError(self._message(status, error))

    def complete(self, messages, effort=None, tools=None, progress=None):
        models = self.list_models()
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
            from .webtools import tool_specs
            body["tools"] = [dict(type="function", **spec["function"]) for spec in tool_specs()]
        for round_number in range(MAX_TOOL_ROUNDS + 1):
            if tools is not None and round_number == MAX_TOOL_ROUNDS:
                body["tool_choice"] = "none"
            answer, output = self._request(body)
            calls = [item for item in output if item.get("type") == "function_call"]
            if not calls:
                self.usage_limit_at = self._usage_limit_until = None
                return answer.strip()
            if tools is None or round_number == MAX_TOOL_ROUNDS:
                raise ChatGPTError("ChatGPT exceeded the web tool limit.")
            # With store:false nothing is kept server-side, so output items
            # (reasoning, ids) cannot be referenced again; resend the calls only.
            body["input"].extend(dict(type="function_call", call_id=call["call_id"],
                                      name=call["name"], arguments=call.get("arguments") or "{}")
                                 for call in calls)
            for call in calls:
                name, arguments = call["name"], call.get("arguments") or "{}"
                if progress is not None:
                    try:
                        progress(tools.describe(name, arguments))
                    except Exception:
                        pass
                body["input"].append(dict(type="function_call_output", call_id=call["call_id"],
                                          output=tools.call(name, arguments)))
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
