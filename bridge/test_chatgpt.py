from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import copy
import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import uuid

from bridge.chatgpt_auth import (AuthAttempt, ChatGPTAuth, ChatGPTError, ChatGPTUsageLimit, CredentialStore,
    DIRECT_SCOPE, ISSUER, RESOURCE, TOKEN, TERMINAL_REFRESH, SIGNIN, Reply, dpapi, log_error)
from bridge.chatgpt_backend import ChatGPTPlanBackend, InferenceHTTP, NO_RETRY, USAGE_LIMIT_PAUSE_SECONDS, sse_events
from bridge.model_limits import AnswerBudget


def credentials(**changes):
    record = dict(client_id="oaiapp_test", subject="subject", email="test@example.invalid",
                  issuer=ISSUER, ext_agent_host_id="urn:uuid:test", id_token="id-secret",
                  access_token="access-secret", refresh_token="refresh-secret", token_type="Bearer",
                  expires_at=5000, scopes=[DIRECT_SCOPE], saved_at="2026-10-23T00:00:00+00:00")
    record.update(changes)
    return record


def tokens(**changes):
    result = dict(access_token="new-access", refresh_token="new-refresh", token_type="Bearer",
                  expires_in=3600, scope=DIRECT_SCOPE)
    result.update(changes)
    return result


class MemoryStore:
    def __init__(self, record=None):
        self.record = copy.deepcopy(record or {})
        self.lock = threading.RLock()
        self.writes = 0

    @contextmanager
    def locked(self):
        with self.lock:
            yield

    def load(self):
        return copy.deepcopy(self.record)

    def save(self, record):
        self.record = copy.deepcopy(record)
        self.writes += 1

    clear = CredentialStore.clear

    def forget(self):
        self.record = {}


class FakeHTTP:
    def __init__(self, replies=(), streams=()):
        self.replies, self.streams = list(replies), list(streams)
        self.requests, self.bodies = [], []
        self.active, self.maximum = 0, 0

    def get(self, url, **kwargs):
        self.requests.append(("GET", url, copy.deepcopy(kwargs)))
        if self.replies:
            return self.replies.pop(0)
        return Reply(200, {"models": [dict(slug="first", display_name="First", visibility="list"),
            dict(slug="hidden", visibility="hide"), dict(slug="second", display_name="Second", visibility="list")]})

    def post(self, url, **kwargs):
        self.requests.append(("POST", url, copy.deepcopy(kwargs)))
        return self.replies.pop(0)

    @contextmanager
    def stream(self, body, token):
        self.bodies.append(copy.deepcopy(body))
        self.requests.append(("STREAM", RESOURCE + "/responses", token))
        response, events = self.streams.pop(0)
        yield response, iter(events)


def completed(text="answer", output=None):
    return Reply(200, {}), [dict(type="response.output_text.delta", delta=text),
        dict(type="response.completed", response={"output": output or []})]


def failure(code, status=400, param=None):
    return Reply(status, {"error": dict(code=code, param=param)}, {"x-request-id": "req-test"}), []


class AuthTests(unittest.TestCase):
    def test_redacts_openai_api_keys(self):
        from bridge.chatgpt_auth import redact_text
        for key in ("sk-" + "aB_9-" * 4, "sk-proj-" + "aB_9-" * 4):
            self.assertEqual(redact_text("before " + key + " after"), "before [api-key] after")

    def test_email_redaction_scans_long_runs_without_at_signs(self):
        from bridge.chatgpt_auth import redact_text

        self.assertEqual(redact_text("Send to <alice+tag@dept.example.org> or bob@example.com."),
                         "Send to <[email]> or [email].")
        self.assertEqual(redact_text("a@b.c+tail@d.e name@localhost"), "[email][email] name@localhost")
        text = "name." * 40_000
        started = time.perf_counter()
        self.assertEqual(redact_text(text), text)
        self.assertLess(time.perf_counter() - started, 0.5)

    def test_error_log_omits_server_content(self):
        response = Reply(400, {"error": {"code": "failed", "message": "private question and answer"},
                               "input": "private context", "api_key": "sk-" + "x" * 20})
        with self.assertLogs("bridge.chatgpt_auth", level="WARNING") as logs:
            log_error(response)
        self.assertNotIn("private", str(logs.output))
        self.assertNotIn("sk-", str(logs.output))

    def setUp(self):
        # Fail every accidental real HTTP request, including SDK httpx2 requests.
        self.patches = [patch("bridge.chatgpt_auth.build_opener", side_effect=AssertionError("real network forbidden"))]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.store = MemoryStore()
        self.http = FakeHTTP()
        self.sleeps = []
        self.auth = ChatGPTAuth(self.store, self.http, clock=lambda: 1000, sleep=self.sleeps.append)
        self.attempt = AuthAttempt({}, "urn:uuid:test", "http://127.0.0.1:1455/auth/callback")

    def test_first_authorize_and_pkce(self):
        p = {k: v[0] for k, v in parse_qs(urlsplit(self.attempt.url()).query).items()}
        self.assertEqual(p["client_id"], "dynamic_agent_client")
        self.assertEqual(p["agent_name_hint"], "NspireAI")
        self.assertEqual(p["redirect_uri"], self.attempt.redirect_uri)
        self.assertEqual(p["resource"], RESOURCE)
        self.assertEqual(p["response_type"], "code")
        self.assertEqual(p["ext_agent_host_id"], "urn:uuid:test")
        self.assertIn(DIRECT_SCOPE, p["scope"].split())
        self.assertEqual(p["code_challenge_method"], "S256")
        expected = base64.urlsafe_b64encode(hashlib.sha256(self.attempt.verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(p["code_challenge"], expected)
        other = AuthAttempt({}, "urn:uuid:test", self.attempt.redirect_uri)
        self.assertNotEqual(self.attempt.state, other.state)
        self.assertNotEqual(self.attempt.nonce, other.nonce)
        self.assertNotEqual(self.attempt.verifier, other.verifier)

    def test_reauthorize(self):
        attempt = AuthAttempt(credentials(), "host", self.attempt.redirect_uri)
        p = parse_qs(urlsplit(attempt.url()).query)
        self.assertNotIn("agent_name_hint", p)
        self.assertEqual(p["client_id"], ["oaiapp_test"])
        self.assertEqual(p["id_token_hint"], ["id-secret"])
        self.assertEqual(p["login_hint"], ["test@example.invalid"])

    def test_state_first(self):
        with self.assertRaisesRegex(ChatGPTError, "state mismatch"):
            self.auth.exchange(self.attempt, dict(state="bad", error="access_denied"))
        self.assertEqual(self.http.requests, [])

    def test_access_denied(self):
        with self.assertRaisesRegex(ChatGPTError, "cancelled"):
            self.auth.exchange(self.attempt, dict(state=self.attempt.state, error="access_denied"))
        self.assertEqual(self.http.requests, [])

    def test_missing_issued_client(self):
        for issued in (None, "dynamic_agent_client"):
            with self.subTest(issued=issued), self.assertRaisesRegex(ChatGPTError, "incomplete"):
                self.attempt.callback(dict(state=self.attempt.state, client_id=issued, code="secret"))

    def test_changed_client(self):
        attempt = AuthAttempt(credentials(), "host", self.attempt.redirect_uri)
        with self.assertRaisesRegex(ChatGPTError, "different client"):
            attempt.callback(dict(state=attempt.state, client_id="other", code="secret"))

    def test_exchange_body_and_missing_scope(self):
        self.http.replies = [Reply(200, tokens(id_token="signed-id", scope="openid email"))]
        with patch.object(self.auth, "validate_id_token", return_value={"sub": "subject", "email": "label"}) as validate:
            result = self.auth.exchange(self.attempt, dict(state=self.attempt.state,
                client_id="oaiapp_test", code="code-secret"))
        self.assertEqual(self.http.requests[0][2]["data"], dict(grant_type="authorization_code",
            client_id="oaiapp_test", code="code-secret", code_verifier=self.attempt.verifier,
            redirect_uri=self.attempt.redirect_uri, resource=RESOURCE))
        validate.assert_called_once_with("signed-id", "oaiapp_test", self.attempt.nonce)
        self.assertEqual(result["subject"], "subject")
        with self.assertRaisesRegex(ChatGPTError, "plan use isn't enabled"):
            self.auth.credentials()
        self.assertEqual(self.store.load()["access_token"], "new-access")

    def test_exchange_different_identity_preserves_credentials(self):
        self.store.save(credentials())
        attempt = AuthAttempt(credentials(), "host", self.attempt.redirect_uri)
        self.http.replies = [Reply(200, tokens(id_token="signed-id"))]
        with patch.object(self.auth, "validate_id_token", return_value={"sub": "other"}):
            with self.assertRaisesRegex(ChatGPTError, "different account"):
                self.auth.exchange(attempt, dict(state=attempt.state, code="secret"))
        self.assertEqual(self.store.load()["access_token"], "access-secret")

    def test_exchange_invalid_grant(self):
        self.http.replies = [Reply(400, {"error": "invalid_grant"})]
        with self.assertRaisesRegex(ChatGPTError, "start sign-in again"):
            self.auth.exchange(self.attempt, dict(state=self.attempt.state, client_id="issued", code="secret"))
        self.assertEqual(self.store.load(), {})

    def test_refresh_rotation(self):
        self.store.save(credentials(expires_at=1100))
        self.http.replies = [Reply(200, tokens())]
        record = self.auth.credentials()
        self.assertEqual(record["access_token"], "new-access")
        self.assertEqual(record["refresh_token"], "new-refresh")
        self.assertEqual(record["expires_at"], 4600)
        self.assertEqual(self.http.requests[0][2]["data"], dict(grant_type="refresh_token",
            client_id="oaiapp_test", refresh_token="refresh-secret", resource=RESOURCE))
        self.assertEqual(record, self.store.load())

    def test_refresh_terminal_errors(self):
        for code in TERMINAL_REFRESH:
            with self.subTest(code=code):
                self.store.save(credentials(expires_at=1100))
                self.http.replies = [Reply(400, {"error": code})]
                with self.assertRaisesRegex(ChatGPTError, "sign-in was rejected"):
                    self.auth.credentials()
                self.assertEqual(self.store.load()["client_id"], "oaiapp_test")
                self.assertEqual(self.store.load()["ext_agent_host_id"], "urn:uuid:test")
                self.assertEqual(self.store.load()["email"], "test@example.invalid")
                self.assertNotIn("refresh_token", self.store.load())

    def test_refresh_configuration_and_server_errors_keep_tokens(self):
        for code, status in (("invalid_client", 400), ("unavailable", 503)):
            self.store.save(credentials(expires_at=1100))
            self.http.replies = [Reply(status, {"error": code})]
            with self.assertRaises(ChatGPTError):
                self.auth.credentials()
            self.assertEqual(self.store.load()["refresh_token"], "refresh-secret")

    def test_refresh_network_error_keeps_tokens(self):
        self.store.save(credentials(expires_at=1100))
        with patch.object(self.http, "post", side_effect=ChatGPTError("network unavailable")):
            with self.assertRaises(ChatGPTError):
                self.auth.credentials()
        self.assertEqual(self.store.load()["refresh_token"], "refresh-secret")

    def test_refresh_scope_loss_is_saved_and_disabled(self):
        self.store.save(credentials(expires_at=1100))
        self.http.replies = [Reply(200, tokens(scope="openid"))]
        with self.assertRaisesRegex(ChatGPTError, "plan use isn't enabled"):
            self.auth.credentials()
        self.assertEqual(self.store.load()["refresh_token"], "new-refresh")
        self.assertEqual(self.store.load()["scopes"], ["openid"])

    def test_refresh_without_scope_keeps_grant(self):
        self.store.save(credentials(expires_at=1100))
        reply = tokens()
        reply.pop("scope", None)
        self.http.replies = [Reply(200, reply)]
        record = self.auth.credentials()
        self.assertIn(DIRECT_SCOPE, record["scopes"])
        self.assertEqual(record["refresh_token"], "new-refresh")

    def test_concurrent_refresh_once(self):
        self.store.save(credentials(expires_at=1100))
        self.http.replies = [Reply(200, tokens())]
        other = ChatGPTAuth(self.store, self.http, clock=lambda: 1000)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: (self.auth if i % 2 else other).credentials(), range(8)))
        self.assertEqual(len(self.http.requests), 1)
        self.assertTrue(all(r["refresh_token"] == "new-refresh" for r in results))

    def test_earliest_refresh(self):
        self.store.save(credentials(earliest_refresh_at=900))
        self.http.replies = [Reply(200, tokens())]
        self.auth.credentials()
        self.assertEqual(len(self.http.requests), 1)

    def test_not_signed_in_then_live_credentials(self):
        with self.assertRaisesRegex(ChatGPTError, "NspireAI app on the PC"):
            self.auth.credentials()
        self.store.save(credentials())
        self.assertEqual(self.auth.credentials()["subject"], "subject")

    def test_signout(self):
        self.store.save(credentials())
        self.http.replies = [Reply(200, dict(jwks_uri=ISSUER + "/keys", revocation_endpoint=ISSUER + "/revoke")), Reply(200, {})]
        self.assertTrue(self.auth.signout())
        self.assertEqual(self.http.requests[-1][2]["data"], dict(token="refresh-secret",
            token_type_hint="refresh_token", client_id="oaiapp_test"))
        self.assertEqual(self.store.load(), {})

    def test_signout_unconfirmed_still_forgets_account(self):
        self.store.save(credentials())
        with patch.object(self.auth, "configuration", side_effect=ChatGPTError("offline")):
            self.assertFalse(self.auth.signout())
        self.assertEqual(self.store.load(), {})

    def test_signout_retries_network_and_5xx_with_token_available(self):
        for replies in ((ChatGPTError("offline"), Reply(503, {}), Reply(200, {})),
                        (Reply(500, {}), Reply(502, {}), Reply(503, {})),
                        (Reply(400, {}),), (Reply(401, {}),)):
            with self.subTest(replies=replies):
                self.store.save(credentials())
                self.sleeps.clear()
                def post(*args, **kwargs):
                    self.assertEqual(self.store.load()["refresh_token"], "refresh-secret")
                    reply = pending.pop(0)
                    if isinstance(reply, Exception):
                        raise reply
                    return reply
                pending = list(replies)
                with patch.object(self.auth, "configuration", return_value={"revocation_endpoint": ISSUER + "/revoke"}), \
                        patch.object(self.http, "post", side_effect=post) as request:
                    self.assertEqual(self.auth.signout(), replies[-1].status_code == 200)
                self.assertEqual(request.call_count, len(replies))
                self.assertEqual(self.sleeps, [1, 3] if len(replies) == 3 else [])
                self.assertEqual(self.store.load(), {})

    def test_short_ascii_signin_messages(self):
        for prefix in ("ChatGPT is not signed in. ", "ChatGPT plan use isn't enabled. "):
            message = prefix + SIGNIN
            self.assertTrue(message.isascii())
            self.assertLessEqual(len(message), 90)

    def test_cli_signout_unconfirmed_notice(self):
        from scripts.chatgpt import main
        with patch("scripts.chatgpt.ChatGPTAuth") as auth, patch("sys.stdout", new_callable=io.StringIO) as output:
            auth.return_value.signout.return_value = False
            self.assertEqual(main(["signout"]), 0)
        self.assertEqual(output.getvalue().strip(),
            "Signed out on this PC. ChatGPT didn't confirm the sign-out; to be sure, "
            "disconnect NspireAI in ChatGPT settings.")

    def test_log_redacts_email_jwt_bearer_and_authorize_url(self):
        secrets = ["person@example.com", "eyJheader.payload", "eyJheader.payload.signature", "opaque-bearer"]
        url = "https://auth.openai.com/authorize?" + "&".join(
            key + "=" + key + "-secret" for key in
            ("id_token_hint", "code", "state", "nonce", "code_verifier", "login_hint"))
        reply = Reply(400, {"error": {"code": "failed", "message": " ".join(secrets[:-1]) + " Bearer opaque-bearer " + url}})
        with self.assertLogs("bridge.chatgpt_auth", level="WARNING") as logs:
            log_error(reply)
        text = " ".join(logs.output)
        for secret in secrets + [key + "-secret" for key in
                                ("id_token_hint", "code", "state", "nonce", "code_verifier", "login_hint")]:
            self.assertNotIn(secret, text)

    def test_logs_do_not_contain_tokens_or_server_prose(self):
        response = Reply(401, {"error": {"code": "invalid_grant", "message": "access-secret",
            "access_token": "access-secret"}}, {"x-request-id": "request"})
        with self.assertLogs("bridge.chatgpt_auth", level="WARNING") as logs:
            log_error(response, ("access-secret",))
        text = str(logs.output)
        self.assertNotIn("access-secret", text)
        self.assertIn("invalid_grant", text)
        self.assertIn("401", text)
        self.assertIn("request", text)

    def test_listener_starts_before_opener_and_falls_back(self):
        sequence, returned = [], {}
        self.store.host_id = lambda: "urn:uuid:test"
        auth = self.auth

        class Server:
            server_port = 54321
            def __init__(self, address, handler):
                sequence.append(address)
                if address[1] == 1455:
                    raise OSError("busy")
                self.handler = handler
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def handle_request(self):
                request = object.__new__(self.handler)
                state = returned["state"] if 400 in sequence else "wrong"
                request.path = "/auth/callback?state=" + state + "&code=fake&client_id=oaiapp_test"
                request.send_response = lambda status: sequence.append(status)
                request.send_error = lambda status, *_: sequence.append(status)
                request.send_header = lambda *args: None
                request.end_headers = lambda: None
                request.wfile = io.BytesIO()
                request.do_GET()
                returned["html"] = request.wfile.getvalue()

        def opener(url):
            sequence.append("open")
            params = parse_qs(urlsplit(url).query)
            returned["state"] = params["state"][0]
            self.assertEqual(params["redirect_uri"], ["http://127.0.0.1:54321/auth/callback"])

        self.http.replies = [Reply(200, tokens(id_token="signed-id"))]
        with patch("bridge.chatgpt_auth.HTTPServer", Server), patch.object(auth, "validate_id_token", return_value={"sub": "subject"}):
            record = auth.signin(opener=opener, output=lambda url: sequence.append("print"))
        self.assertEqual(sequence[:4], [("127.0.0.1", 1455), ("127.0.0.1", 0), "print", "open"])
        self.assertEqual(sequence[4:], [400, 200])
        self.assertIn(b"Signed in, you can close this tab", returned["html"])
        self.assertEqual(record["client_id"], "oaiapp_test")

    def test_printed_authorization_url_omits_id_token(self):
        from scripts.chatgpt import show_authorize_url
        attempt = AuthAttempt(credentials(), "host", self.attempt.redirect_uri)
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            show_authorize_url(attempt.url())
        self.assertNotIn("id-secret", output.getvalue())
        self.assertNotIn("id_token_hint", output.getvalue())


try:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:
    jwt = None


@unittest.skipIf(jwt is None, "PyJWT[crypto] could not be installed in this sandbox")
class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key()))
        cls.jwk.update(kid="local", alg="RS256", use="sig")

    def validate(self, **changes):
        now = time.time()
        claims = dict(iss=ISSUER, sub="subject", aud="oaiapp_test", exp=now + 600, nonce="nonce")
        claims.update(changes)
        token = jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "local"})
        http = FakeHTTP([Reply(200, dict(jwks_uri=ISSUER + "/keys", revocation_endpoint=ISSUER + "/revoke")),
                         Reply(200, {"keys": [self.jwk]})])
        return ChatGPTAuth(MemoryStore(), http, clock=lambda: now).validate_id_token(token, "oaiapp_test", "nonce")

    def test_valid_local_signature(self):
        self.assertEqual(self.validate()["sub"], "subject")

    def test_invalid_issuer(self):
        with self.assertRaises(ChatGPTError):
            self.validate(iss="https://wrong.invalid")

    def test_invalid_audience(self):
        with self.assertRaises(ChatGPTError):
            self.validate(aud="other")

    def test_expired(self):
        with self.assertRaises(ChatGPTError):
            self.validate(exp=0)

    def test_nonce_mismatch(self):
        with self.assertRaises(ChatGPTError):
            self.validate(nonce="other")

    def test_wrong_signature(self):
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        token = jwt.encode(dict(iss=ISSUER, sub="s", aud="oaiapp_test", exp=time.time()+600, nonce="nonce"),
                           other, algorithm="RS256", headers={"kid": "local"})
        http = FakeHTTP([Reply(200, dict(jwks_uri=ISSUER + "/keys", revocation_endpoint=ISSUER + "/revoke")),
                         Reply(200, {"keys": [self.jwk]})])
        with self.assertRaises(ChatGPTError):
            ChatGPTAuth(MemoryStore(), http).validate_id_token(token, "oaiapp_test", "nonce")


class DiskStoreTests(unittest.TestCase):
    def test_forget_expired_account_allows_a_different_signin(self):
        store = CredentialStore(self.home)
        with store.locked():
            host = store.host_id()
            store.save(credentials(expires_at=1000, ext_agent_host_id=host))
        expired_path = self.home / (store._active_name() + ".dat")
        http = FakeHTTP([Reply(400, {"error": "invalid_grant"}), Reply(200, tokens(id_token="signed-id"))])
        auth = ChatGPTAuth(store, http, clock=lambda: 1000)
        with self.assertRaisesRegex(ChatGPTError, "sign-in was rejected"):
            auth.credentials()
        saved = store.load()
        self.assertEqual((saved["client_id"], saved["subject"]), ("oaiapp_test", "subject"))
        self.assertNotIn("refresh_token", saved)
        self.assertTrue(auth.signout())
        self.assertEqual(len(http.requests), 1)
        self.assertFalse(expired_path.exists())
        self.assertEqual(store.load(), {})

        attempt = AuthAttempt(store.load(), host, "http://127.0.0.1:1455/auth/callback")
        with patch.object(auth, "validate_id_token", return_value={"sub": "other"}):
            record = auth.exchange(attempt, dict(state=attempt.state, client_id="oaiapp_new", code="fake"))
        self.assertEqual((record["client_id"], record["subject"]), ("oaiapp_new", "other"))

    def test_signout_removes_active_registration_and_allows_another_account(self):
        store = CredentialStore(self.home)
        with store.locked():
            host = store.host_id()
            store.save(credentials(client_id="oaiapp_other", subject="other"))
            other_path = self.home / ((self.home / "active").read_text() + ".dat")
            store.save(credentials(ext_agent_host_id=host))
        signed_out_path = self.home / ((self.home / "active").read_text() + ".dat")
        http = FakeHTTP([Reply(200, dict(jwks_uri=ISSUER + "/keys", revocation_endpoint=ISSUER + "/revoke")),
                         Reply(200, {}), Reply(200, tokens(id_token="signed-id"))])
        auth = ChatGPTAuth(store, http, clock=lambda: 1000)
        self.assertTrue(auth.signout())
        self.assertFalse((self.home / "active").exists())
        self.assertFalse(signed_out_path.exists())
        self.assertTrue(other_path.is_file())
        self.assertEqual(store.host_id(), host)
        self.assertEqual(store.load(), {})
        self.assertTrue(auth.signout())

        attempt = AuthAttempt(store.load(), host, "http://127.0.0.1:1455/auth/callback")
        params = parse_qs(urlsplit(attempt.url()).query)
        self.assertEqual(params["client_id"], ["dynamic_agent_client"])
        self.assertNotIn("login_hint", params)
        self.assertNotIn("id_token_hint", params)
        new_client = "oaiapp_new"
        with patch.object(auth, "validate_id_token", return_value={"sub": "new-account"}) as validate:
            record = auth.exchange(attempt, dict(state=attempt.state, client_id=new_client, code="fake"))
        validate.assert_called_once_with("signed-id", new_client, attempt.nonce)
        self.assertEqual((record["client_id"], record["subject"]), (new_client, "new-account"))
        self.assertEqual(store.load(), record)

    def test_credential_files_have_independent_read_limits(self):
        from bridge import chatgpt_auth

        store = CredentialStore(self.home)
        with patch.object(chatgpt_auth, "MAX_CREDENTIAL_METADATA_BYTES", 64):
            (self.home / "host-id").write_bytes(b"x" * 65)
            with store.locked():
                self.assertEqual(store.host_id(), (self.home / "host-id").read_text())
            (self.home / "active").write_bytes(b"a" * 65)
            with self.assertRaisesRegex(ChatGPTError, "credentials"):
                store.load()
        (self.home / "active").write_bytes(b"a" * 64)
        (self.home / ("a" * 64 + ".dat")).write_bytes(b"x" * 17)
        with patch.object(chatgpt_auth, "MAX_CREDENTIAL_BLOB_BYTES", 16), \
                patch.object(chatgpt_auth, "dpapi") as decrypt:
            with self.assertRaisesRegex(ChatGPTError, "credentials"):
                store.load()
            decrypt.assert_not_called()

    def test_damaged_host_id_is_regenerated_without_losing_api_key(self):
        from bridge.chatgpt_auth import HOST_ID_FILE

        store = CredentialStore(self.home)
        key = "sk-proj-" + "A" * 32
        host_path = self.home / HOST_ID_FILE
        with patch("bridge.chatgpt_auth.dpapi", side_effect=lambda data, **_: data):
            store.save_api_key(key)
            for read in (dict(return_value=b"urn:uuid:invalid"), dict(side_effect=PermissionError)):
                with self.subTest(read=read), store.locked():
                    with patch("bridge.chatgpt_auth.read_bytes", **read) as read_bytes:
                        repaired = store.host_id()
                        read_bytes.assert_called_once()
                    self.assertEqual(uuid.UUID(repaired[9:]).version, 4)
                    self.assertEqual(host_path.read_text(), repaired)
                    self.assertEqual(store.host_id(), repaired)
                    self.assertEqual(store.load_api_key(), key)

    def test_malformed_credential_records_are_rejected(self):
        store = CredentialStore(self.home)
        (self.home / "active").write_bytes(b"a" * 64)
        blob = self.home / ("a" * 64 + ".dat")
        for record in ([], {}, {"client_id": 4}, credentials(scopes="direct"),
                       credentials(expires_at=True), credentials(earliest_refresh_at=float("inf")),
                       credentials(access_token=["token"])):
            with self.subTest(record=type(record).__name__):
                raw = json.dumps(record).encode()
                blob.write_bytes(dpapi(raw) if os.name == "nt" else raw)
                with self.assertRaisesRegex(ChatGPTError, "credentials"):
                    store.load()

    def setUp(self):
        self.home = Path(tempfile.gettempdir()) / ("chatgpt-test-" + uuid.uuid4().hex)
        self.home.mkdir(parents=True)
        self.addCleanup(lambda: shutil.rmtree(self.home))
        # Disk tests exercise DPAPI, but never change real ACLs.
        acl = patch.object(CredentialStore, "_secure_folder")
        acl.start()
        self.addCleanup(acl.stop)

    def test_atomic_record_and_host_id(self):
        store = CredentialStore(self.home)
        with store.locked():
            host = store.host_id()
            self.assertTrue(host.startswith("urn:uuid:"))
            self.assertEqual(uuid.UUID(host[9:]).version, 4)
            store.save(credentials(ext_agent_host_id=host))
        other = CredentialStore(self.home)
        self.assertEqual(other.load()["access_token"], "access-secret")
        self.assertEqual(other.host_id(), host)
        store.clear(store.load())
        self.assertEqual(other.host_id(), host)
        self.assertNotIn("access_token", other.load())
        if os.name == "nt":
            self.assertNotIn(b"access-secret", next(self.home.glob("*.dat")).read_bytes())

    def test_separate_stores_serialize_refresh(self):
        store = CredentialStore(self.home)
        with store.locked():
            store.save(credentials(expires_at=1100))
        http = FakeHTTP([Reply(200, tokens())])
        auths = [ChatGPTAuth(CredentialStore(self.home), http, clock=lambda: 1000) for _ in range(4)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda auth: auth.credentials(), auths))
        self.assertEqual(len(http.requests), 1)

    @unittest.skipUnless(os.name == "nt", "DPAPI is Windows only")
    def test_dpapi_roundtrip(self):
        raw = b"large-id-token" * 1000
        encrypted = dpapi(raw)
        self.assertNotIn(raw, encrypted)
        self.assertEqual(dpapi(encrypted, decrypt=True), raw)


@unittest.skipUnless(os.name == "nt", "Windows ACLs only")
class CredentialACLTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.gettempdir()) / ("acl-test-" + uuid.uuid4().hex)
        self.home.mkdir(parents=True)
        self.addCleanup(lambda: shutil.rmtree(self.home))

    def test_migrates_existing_folder_once_and_inherits_file_permissions(self):
        runner = Mock(return_value=Mock(stdout='"domain\\user","S-1-5-21-123"\n'))
        store = CredentialStore(self.home, runner=runner)
        self.assertTrue((self.home / ".acl-v1").exists())
        commands = [call.args[0] for call in runner.call_args_list]
        self.assertEqual(commands, [["whoami", "/user", "/fo", "csv", "/nh"],
            ["icacls", str(self.home), "/grant:r", "*S-1-5-21-123:(OI)(CI)F",
             "*S-1-5-18:(OI)(CI)F", "/inheritance:r"]])
        for call in runner.call_args_list:
            self.assertEqual(call.kwargs["creationflags"], 0x08000000)
            self.assertEqual(call.kwargs["timeout"], 10)
            self.assertTrue(call.kwargs["check"])
        store._write("test", b"test")
        CredentialStore(self.home, runner=runner)
        self.assertEqual(runner.call_count, 2)

    def test_new_folder_secured_before_write(self):
        runner = Mock(return_value=Mock(stdout='"user","S-1-5-21-123"\n'))
        store = CredentialStore(self.home / "new", runner=runner)
        self.assertEqual(runner.call_count, 0)
        store._write("test", b"test")
        self.assertTrue((store.home / ".acl-v1").exists())
        self.assertEqual(runner.call_count, 2)

    def test_failure_warns_once_and_keeps_signin_available_without_marker(self):
        runner = Mock(side_effect=OSError("unavailable"))
        with self.assertLogs("bridge.chatgpt_auth", level="WARNING") as logs:
            store = CredentialStore(self.home, runner=runner)
            store._write("test", b"test")
            store._write("test2", b"test")
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(runner.call_count, 1)
        self.assertFalse((self.home / ".acl-v1").exists())


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(credentials())
        self.http = FakeHTTP(streams=[completed()])
        self.auth = ChatGPTAuth(self.store, self.http, clock=lambda: 1000)
        self.sleeps = []
        self.backend = ChatGPTPlanBackend(auth=self.auth, http=self.http, sleep=self.sleeps.append)
        self.messages = [dict(role="system", content="system text"), dict(role="user", content="hello")]

    def test_pack_system_message_is_joined_into_instructions(self):
        pack = "<context_material>\nreference\n</context_material>"
        messages = [self.messages[0], dict(role="system", content=pack),
                    dict(role="user", content="first"), dict(role="assistant", content="answer"),
                    dict(role="user", content="next")]
        self.backend.complete(messages)
        body = self.http.bodies[0]
        self.assertEqual(body["instructions"], "system text\n\n" + pack)
        self.assertEqual(body["input"], messages[2:])

    def test_request_body_and_history(self):
        self.assertEqual(self.backend.complete(self.messages), "answer")
        self.assertEqual(self.http.bodies[0], dict(model="first", store=False, stream=True,
            instructions="system text", input=[dict(role="user", content="hello")],
            reasoning={"effort": "high"}))
        self.assertEqual(self.messages[0]["role"], "system")

    def test_models_server_order_selection_and_cache(self):
        self.assertEqual(self.backend.list_models(), [dict(slug="first", display_name="First"),
                                                    dict(slug="second", display_name="Second")])
        self.backend.list_models()
        self.assertEqual(len(self.http.requests), 1)
        with patch.dict(os.environ, {"CHATGPT_MODEL": "second"}):
            self.backend.complete(self.messages)
        self.assertEqual(self.http.bodies[0]["model"], "second")

    def test_unlisted_model_falls_back(self):
        with patch.dict(os.environ, {"CHATGPT_MODEL": "unlisted"}):
            self.backend.complete(self.messages)
        self.assertEqual(self.backend.model, "first")

    def test_account_change_refreshes_models(self):
        self.backend.list_models()
        self.store.save(credentials(subject="other"))
        self.backend.list_models()
        self.assertEqual(len(self.http.requests), 2)

    def test_sse_huge_integer_does_not_fail_the_stream(self):
        big = "9" * 5000
        lines = ['data: {"type":"x.extra","value":' + big + '}', "",
                 'data: {"type":"response.output_text.delta","delta":"A","sequence_number":3}', ""]
        events = list(sse_events(lines))
        self.assertEqual(events[0]["value"], float("inf"))
        self.assertEqual(events[1]["sequence_number"], 3)

    def test_sse_multiline_comments_and_deltas(self):
        lines = [": keepalive", "event: ignored", 'data: {"type":"response.output_text.delta",',
                 'data: "delta":"A"}', "", 'data: {"type":"response.completed","response":{"output":[]}}', ""]
        events = list(sse_events(lines))
        self.http.streams = [(Reply(200, {}), events)]
        deltas = []
        self.backend.on_delta = deltas.append
        self.assertEqual(self.backend.complete(self.messages), "A")
        self.assertEqual(deltas, ["A"])

    def test_refusal_delta_and_final_content_are_saved_as_an_answer(self):
        refusal = "I can't help with that request."
        delta = dict(type="response.refusal.delta", delta=refusal)
        text = dict(type="message", content=[dict(type="refusal", refusal=refusal)])
        for events, output in (([delta], []), ([], [text]), ([delta], [text])):
            with self.subTest(events=events, output=output):
                self.backend.reset()
                on_delta = self.backend.on_delta = Mock()
                _, terminal = completed("", output)
                self.http.streams = [(Reply(200, {}), [*events, terminal[-1]])]
                self.assertEqual(self.backend.answer("hello"), refusal)
                self.assertEqual(self.backend.messages[-1], dict(role="assistant", content=refusal))
                if events:
                    on_delta.assert_called_once_with(refusal)
                else:
                    on_delta.assert_not_called()

    def test_sse_failed_incomplete_truncated(self):
        for events in ([dict(type="response.failed", response={"error": {"code": "failed"}})],
                       [dict(type="response.incomplete", response={})],
                       [dict(type="response.output_text.delta", delta="partial")], []):
            with self.subTest(events=events), self.assertRaises(ChatGPTError):
                self.http.streams = [(Reply(200, {}), events)]
                self.backend.complete(self.messages)

    def test_sse_partial_terminal_frame_not_accepted(self):
        self.assertEqual(list(sse_events(['data: {"type":"response.completed"}'])), [])

    def test_each_nonretry_error(self):
        for code in NO_RETRY:
            with self.subTest(code=code):
                self.backend._usage_limit_until = None
                self.http.streams = [failure(code, 401)]
                with self.assertRaises(ChatGPTError) as caught:
                    self.backend.complete(self.messages)
                self.assertLess(len(str(caught.exception)), 180)
                self.assertEqual(len(self.http.streams), 0)
        self.assertEqual(self.sleeps, [])

    def test_usage_limit_pauses_all_api_calls_and_success_clears(self):
        now = [100.0]
        self.backend.clock = lambda: now[0]
        self.backend.wall_clock = lambda: 1700000000.0
        self.http.streams = [failure("subscription_sharing_usage_limit_exceeded", 429), completed()]
        with self.assertRaises(ChatGPTUsageLimit) as caught:
            self.backend.complete(self.messages)
        self.assertEqual(str(caught.exception), "ChatGPT usage limit reached. Manage usage in ChatGPT settings.")
        self.assertLess(len(str(caught.exception)), 90)
        self.assertEqual(self.backend.usage_limit_at, 1700000000.0)
        count = len(self.http.requests)
        now[0] += USAGE_LIMIT_PAUSE_SECONDS - 0.01
        for action in (lambda: self.backend.complete(self.messages), self.backend.list_models,
                       lambda: self.backend._request({}, AnswerBudget(self.backend.clock), self.backend._account),
                       lambda: self.backend._get_models(credentials())):
            with self.assertRaises(ChatGPTUsageLimit):
                action()
        self.assertEqual(len(self.http.requests), count)
        now[0] += 0.01
        self.assertEqual(self.backend.complete(self.messages), "answer")
        self.assertIsNone(self.backend.usage_limit_at)
        self.assertIsNone(self.backend._usage_limit_until)

    def test_models_and_stream_event_usage_limits(self):
        for source in ("models", "event"):
            with self.subTest(source=source):
                self.backend._usage_limit_until = None
                self.backend._models = None
                if source == "models":
                    self.http.replies = [Reply(429, {"error": {"code": "subscription_sharing_usage_limit_exceeded"}})]
                else:
                    self.http.streams = [(Reply(200, {}), [{"type": "response.failed", "response": {
                        "error": {"code": "subscription_sharing_usage_limit_exceeded"}}}])]
                with self.assertRaises(ChatGPTUsageLimit):
                    self.backend.complete(self.messages)
                count = len(self.http.requests)
                with self.assertRaises(ChatGPTUsageLimit):
                    self.backend.complete(self.messages)
                self.assertEqual(len(self.http.requests), count)
                self.assertIsNotNone(self.backend.usage_limit_at)

    def test_eligible_and_limit_messages(self):
        for code, text in (("subscription_sharing_user_not_eligible", "can't use its plan"),
                           ("subscription_sharing_usage_limit_exceeded", "Manage usage")):
            self.http.streams = [failure(code)]
            with self.assertRaisesRegex(ChatGPTError, text):
                self.backend.complete(self.messages)

    def test_503_bounded_retry(self):
        for code in ("unavailable", "subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"):
            self.sleeps.clear()
            self.http.streams = [failure(code, 503) for _ in range(3)]
            with self.assertRaises(ChatGPTError):
                self.backend.complete(self.messages)
            self.assertEqual(self.sleeps, [2, 5])

    def test_stream_usage_error_retries(self):
        self.http.streams = [(Reply(200, {}), [dict(type="response.failed", response={"error":
            {"code": "subscription_sharing_usage_unavailable"}})]), completed()]
        self.assertEqual(self.backend.complete(self.messages), "answer")
        self.assertEqual(self.sleeps, [2])

    def test_stream_overloaded_error_retries_then_says_unavailable(self):
        overloaded = (Reply(200, {}), [dict(type="error", error={"code": "server_is_overloaded"})])
        self.http.streams = [overloaded, completed()]
        with self.assertLogs("bridge.chatgpt_auth", level="WARNING"):
            self.assertEqual(self.backend.complete(self.messages), "answer")
        self.assertEqual(self.sleeps, [2])
        self.sleeps.clear()
        self.http.streams = [overloaded, overloaded, overloaded]
        with self.assertLogs("bridge.chatgpt_auth", level="WARNING"),                 self.assertRaisesRegex(ChatGPTError, "temporarily unavailable"):
            self.backend.complete(self.messages)
        self.assertEqual(self.sleeps, [2, 5])

    def test_reasoning_fallback_cached(self):
        self.http.streams = [failure("subscription_sharing_unsupported_capability", param="reasoning.effort"),
                             completed(), completed()]
        self.backend.complete(self.messages, effort="max")
        self.backend.complete(self.messages, effort="high")
        self.assertEqual(self.http.bodies[0]["reasoning"], {"effort": "high"})
        self.assertNotIn("reasoning", self.http.bodies[1])
        self.assertNotIn("reasoning", self.http.bodies[2])

    def test_other_unsupported_capability_not_retried(self):
        self.http.streams = [failure("subscription_sharing_unsupported_capability", param="tools")]
        with self.assertRaisesRegex(ChatGPTError, "tools"):
            self.backend.complete(self.messages)
        self.assertEqual(len(self.http.bodies), 1)

    def test_effort_mapping(self):
        for default, effort, expected in ((None, None, "high"), (None, "off", "high"), ("off", None, None),
                                          ("off", "off", None), ("low", "off", "low"), ("off", "low", "low"),
                                          ("off", "high", "high"), ("off", "max", "high")):
            env = {"CHATGPT_REASONING": default} if default else {}
            with patch.dict(os.environ, env), patch("bridge.chatgpt_backend.read_env_file", return_value={}):
                if not default:
                    os.environ.pop("CHATGPT_REASONING", None)
                self.http.streams = [completed()]
                self.backend.complete(self.messages, effort=effort)
            self.assertEqual(self.http.bodies[-1].get("reasoning"), {"effort": expected} if expected else None)

    def test_401_refresh_then_success(self):
        self.backend.list_models()
        self.http.replies = [Reply(200, tokens())]
        self.http.streams = [failure("unauthorized", 401), completed()]
        self.assertEqual(self.backend.complete(self.messages), "answer")
        self.assertEqual(self.store.load()["access_token"], "new-access")

    def test_401_after_refresh_fails(self):
        self.backend.list_models()
        self.http.replies = [Reply(200, tokens())]
        self.http.streams = [failure("unauthorized", 401), failure("unauthorized", 401)]
        with self.assertRaisesRegex(ChatGPTError, "sign-in was rejected"):
            self.backend.complete(self.messages)

    def test_403_region_no_retry(self):
        self.http.streams = [failure("region", 403)]
        with self.assertRaisesRegex(ChatGPTError, "region or policy"):
            self.backend.complete(self.messages)
        self.assertEqual(len(self.http.bodies), 1)

    def test_tool_loop(self):
        class Tools:
            def describe(self, name, arguments):
                return "Searching"
            def call(self, name, arguments):
                self.called = (name, arguments)
                return "tool result"
        tools, notes = Tools(), []
        call = dict(type="function_call", name="web_search", arguments='{"query":"test"}', call_id="call1", id="fc1")
        reasoning = dict(type="reasoning", id="rs1", summary=[])
        self.http.streams = [completed("", [reasoning, call]), completed("done")]
        self.assertEqual(self.backend.complete(self.messages, tools=tools, progress=notes.append), "done")
        body = self.http.bodies[1]
        # store:false keeps nothing server-side: no reasoning items, no ids.
        self.assertEqual(body["input"][-2], {k: v for k, v in call.items() if k != "id"})
        self.assertNotIn(reasoning, body["input"])
        self.assertEqual(body["input"][-1], dict(type="function_call_output", call_id="call1", output="tool result"))
        self.assertEqual(body["tools"][0]["type"], "function")
        self.assertIn("name", body["tools"][0])
        self.assertNotIn("function", body["tools"][0])
        self.assertEqual(notes, ["Searching"])
        self.assertEqual(tools.called[0], "web_search")

    def test_account_change_stops_the_second_tool_round(self):
        call = dict(type="function_call", name="web_search", arguments="{}", call_id="call1")
        for switched in (credentials(client_id="oaiapp_other"), credentials(subject="other"), {}):
            with self.subTest(client_id=switched.get("client_id"), subject=switched.get("subject")):
                self.store.save(credentials())
                self.http.bodies.clear()
                self.http.streams = [completed("", [call]), completed("done")]

                def switch_account(*args):
                    self.store.save(switched)
                    return "tool result"

                tools = Mock()
                tools.call.side_effect = switch_account
                with self.assertRaisesRegex(ChatGPTError, "account changed while answering"):
                    self.backend.complete(self.messages, tools=tools)
                tools.call.assert_called_once()
                self.assertEqual(len(self.http.bodies), 1)

    def test_account_change_blocks_a_retry_after_backoff(self):
        self.http.streams = [failure("unavailable", 503), completed()]
        self.backend.sleep = lambda _: self.store.save(credentials(subject="other", expires_at=1000))
        with self.assertRaisesRegex(ChatGPTError, "account changed while answering"):
            self.backend.complete(self.messages)
        self.assertEqual([method for method, *_ in self.http.requests], ["GET", "STREAM"])

    def test_tool_round_limit(self):
        from bridge.bridge import MAX_TOOL_ROUNDS
        from unittest.mock import Mock
        tools = Mock()
        tools.call.return_value = "result"
        call = dict(type="function_call", name="web_search", arguments="{}", call_id="call")
        self.http.streams = [completed("", [call]) for _ in range(MAX_TOOL_ROUNDS)] + [completed("done")]
        self.assertEqual(self.backend.complete(self.messages, tools=tools), "done")
        self.assertEqual(tools.call.call_count, MAX_TOOL_ROUNDS)
        self.assertEqual(self.http.bodies[-1]["tool_choice"], "none")

    def test_signin_appearing_without_restart(self):
        self.store.record = {}
        with self.assertRaisesRegex(ChatGPTError, "not signed in"):
            self.backend.complete(self.messages)
        self.store.save(credentials())
        self.assertEqual(self.backend.complete(self.messages), "answer")

    def test_models_401_refresh_and_503_backoff(self):
        self.http.replies = [Reply(401, {"error": {"code": "expired"}}), Reply(200, tokens()),
            Reply(503, {"error": {"code": "unavailable"}}),
            Reply(200, {"models": [dict(slug="listed", display_name="Listed", visibility="list")]})]
        self.assertEqual(self.backend.list_models()[0]["slug"], "listed")
        self.assertEqual(self.sleeps, [5])

    def test_answer_history_reset_and_failed_turn(self):
        self.assertEqual(self.backend.answer("hello"), "answer")
        self.assertEqual(len(self.backend.messages), 2)
        self.http.streams = [failure("bad", 400)]
        with self.assertRaises(ChatGPTError):
            self.backend.answer("failed")
        self.assertEqual(len(self.backend.messages), 2)
        self.backend.reset()
        self.assertEqual(self.backend.messages, [])

    def test_not_signed_in(self):
        self.store.record = {}
        with self.assertRaisesRegex(ChatGPTError, "not signed in"):
            self.backend.complete(self.messages)
        self.assertEqual(self.http.requests, [])

    def test_factory_never_requires_api_key(self):
        from bridge.bridge import make_backend
        with patch("bridge.chatgpt_backend.InferenceHTTP"), patch("bridge.chatgpt_auth.CredentialStore"):
            backend = make_backend("chatgpt", "ignored", None, "https://wrong.invalid", 77)
        self.assertIsInstance(backend, ChatGPTPlanBackend)


class HTTPTransportTests(unittest.TestCase):
    def test_inference_streaming_clients_keep_payload_status_and_request_id(self):
        body = dict(model="first", store=False, stream=True, input=[dict(role="user", content="hello")])
        for fallback in (False, True):
            with self.subTest(httpx2=fallback):
                client = self.fake_http_client(fallback)
                for status, raw in [(200, b'data: {"delta":"local"}\n\n'),
                                    (429, b'{"error":{"code":"usage_limit"}}')]:
                    response = Mock(status_code=status, headers={"x-request-id": "req-local"})
                    response.iter_bytes.return_value = iter([raw])
                    client.client.stream.return_value = nullcontext(response)
                    with client.stream(body, "fake-access") as (reply, events):
                        self.assertEqual(reply.status_code, status)
                        self.assertEqual(reply.headers["x-request-id"], "req-local")
                        if status == 200:
                            self.assertEqual(list(events), [{"delta": "local"}])
                        else:
                            self.assertEqual(list(events), [])
                            self.assertEqual(reply.json()["error"]["code"], "usage_limit")
                request = client.client.stream.call_args
                self.assertEqual(request.args, ("POST", RESOURCE + "/responses"))
                self.assertEqual(request.kwargs["json"], body)
                self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer fake-access")

    def test_inference_limits_error_and_total_stream_bytes_before_parsing(self):
        from bridge import http_limits

        for fallback in (False, True):
            for status in (200, 503):
                with self.subTest(httpx2=fallback, status=status):
                    client = self.fake_http_client(fallback)
                    response = Mock(status_code=status, headers={})

                    def chunks():
                        yield b"\n\n"
                        yield b"\xff\xff"
                        self.fail("response was read past the byte cap")

                    response.iter_bytes.return_value = chunks()
                    client.client.stream.return_value = nullcontext(response)
                    with patch.multiple(http_limits, MAX_HTTP_ANSWER_BYTES=3, MAX_HTTP_ERROR_BYTES=3):
                        if status == 200:
                            with self.assertRaisesRegex(ChatGPTError, "download limit"), \
                                    client.stream({}, "fake") as (_, events):
                                    list(events)
                        else:
                            with client.stream({}, "fake") as (reply, events):
                                self.assertEqual(reply.json(), {})
                                self.assertEqual(list(events), [])

    @staticmethod
    def fake_http_client(fallback):
        module = SimpleNamespace(Client=Mock(), Timeout=Mock())
        with patch.dict(sys.modules, {"httpx": None if fallback else module, "httpx2": module}):
            transport = InferenceHTTP(timeout=17)
        module.Client.assert_called_once_with(timeout=module.Timeout.return_value, follow_redirects=False)
        return transport

    def test_bad_read_timeout_setting_falls_back_instead_of_stopping_the_bridge(self):
        from bridge.chatgpt_backend import DEFAULT_READ_TIMEOUT_SECONDS, READ_TIMEOUT_SETTING

        for raw, expected in (("", DEFAULT_READ_TIMEOUT_SECONDS), ("240", 240.0),
                              ("180s", DEFAULT_READ_TIMEOUT_SECONDS), ("nan", DEFAULT_READ_TIMEOUT_SECONDS),
                              ("inf", DEFAULT_READ_TIMEOUT_SECONDS), ("-5", DEFAULT_READ_TIMEOUT_SECONDS)):
            with self.subTest(raw=raw):
                module = SimpleNamespace(Client=Mock(), Timeout=Mock())
                with patch.dict(os.environ, {READ_TIMEOUT_SETTING: raw}), \
                        patch.dict(sys.modules, {"httpx": module}):
                    InferenceHTTP(timeout=17)
                module.Timeout.assert_called_once_with(17, read=expected)

    def test_auth_bounds_urllib_success_and_error_reads(self):
        from bridge import chatgpt_auth

        for status in (200, 400):
            with self.subTest(status=status):
                read = Mock(return_value=b"xxxxx")
                if status == 200:
                    open_request = Mock(return_value=MagicMock(code=status, read=read))
                else:
                    error = HTTPError(RESOURCE, status, "error", {}, io.BytesIO())
                    error.read = read
                    open_request = Mock(side_effect=error)
                with patch.object(chatgpt_auth, "build_opener", return_value=Mock(open=open_request)), \
                        patch.object(chatgpt_auth, "MAX_AUTH_BODY_BYTES", 4), \
                        patch.object(chatgpt_auth.json, "loads") as parse:
                    with self.assertRaisesRegex(ChatGPTError, "response was too large"):
                        chatgpt_auth.HTTP().get(RESOURCE + "/models")
                    read.assert_called_once_with(5)
                    parse.assert_not_called()


if __name__ == "__main__":
    unittest.main()
