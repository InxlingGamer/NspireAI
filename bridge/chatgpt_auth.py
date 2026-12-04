"""ChatGPT public-client OAuth and host-local, protected credentials."""
from __future__ import annotations

import base64
import csv
import ctypes
import hashlib
import html
import json
import logging
import math
import os
import re
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
import uuid
import warnings
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BufferedReader
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, HTTPSHandler
from urllib.error import HTTPError, URLError

from .deadlines import DeadlineReader
from .hostconfig import default_home
from .hostlock import InstanceLock
from .localfiles import read_bytes

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
DIRECT_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = "openid profile email offline_access resource.invoke " + DIRECT_SCOPE
SIGNIN = "Sign in again in the NspireAI app on the PC."
ACCOUNT_CHANGED = "The ChatGPT account changed while answering. Ask again after signing in on the PC."
TERMINAL_REFRESH = {"invalid_grant", "invalid_refresh_token", "token_expired",
                    "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"}
log = logging.getLogger(__name__)


CALLBACK_READ_SECONDS = 5
MAX_AUTH_BODY_BYTES = 1024 * 1024
MAX_CREDENTIAL_METADATA_BYTES = 256
MAX_CREDENTIAL_BLOB_BYTES = 64 * 1024
_EMAIL_RUN = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+(@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)?")


class ChatGPTError(RuntimeError):
    """Only a short, sanitized message may reach the calculator or traceback."""


class ChatGPTUsageLimit(ChatGPTError):
    def __init__(self):
        super().__init__("ChatGPT usage limit reached. Manage usage in ChatGPT settings.")


def redact_text(value):
    value = re.sub(r"sk-[A-Za-z0-9_-]{16,}", "[api-key]", value)
    value = re.sub(r"(?i)([?&](?:id_token_hint|code|state|nonce|code_verifier|login_hint)=)[^&#\s\"'<>]*",
                   r"\1[redacted]", value)
    value = re.sub(r"(?i)Bearer\s+[^\s\"'<>]+", "Bearer [token]", value)
    value = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?", "[token]", value)
    # Consume each possible local-part run once, even if no domain follows.
    return _EMAIL_RUN.sub(lambda match: "[email]" if match[1] else match[0], value)


def redact(value, secrets_to_hide=()):
    sensitive = {"access_token", "refresh_token", "id_token", "id_token_hint", "code",
                 "code_verifier", "authorization", "code_challenge", "nonce", "state"}
    if isinstance(value, dict):
        return {k: "[redacted]" if k.lower() in sensitive else redact(v, secrets_to_hide)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secrets_to_hide) for v in value]
    if isinstance(value, str):
        for secret in secrets_to_hide:
            if secret:
                value = value.replace(str(secret), "[redacted]")
        # Never log server prose: it may echo credentials or request content.
        return value
    return value


USAGE_FILE = "usage.json"   # in <home>/cache; written by bridge/usage.py


class CredentialsBusy(ChatGPTError):
    """Another thread or process holds the credentials."""


class Reply:
    def __init__(self, status, body, headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def json(self):
        return self.body


def tls_context():
    """Verify certificates the way Windows does.  OpenSSL with the Windows
    store can build auth.openai.com's chain through an expired ISRG Root X2
    cross-certificate (seen on the dev PC, 2026-10-23) that Windows skips."""
    try:
        import truststore
    except ImportError:
        return ssl.create_default_context()
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


class HTTP:
    """Small injectable JSON/form transport; never includes request data in errors."""
    def __init__(self, timeout=45):
        self.timeout = timeout
        self.context = tls_context()

    def request(self, method, url, *, data=None, headers=None):
        headers = dict(headers or {})
        if data is not None:
            data = urlencode(data).encode("ascii")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            try:
                class NoRedirect(HTTPRedirectHandler):
                    def redirect_request(self, *args, **kwargs):
                        return None
                response = build_opener(NoRedirect, HTTPSHandler(context=self.context)).open(
                    Request(url, data=data, headers=headers, method=method), timeout=self.timeout)
            except HTTPError as exc:
                response = exc
            with response:
                raw = response.read(MAX_AUTH_BODY_BYTES + 1)
                if len(raw) > MAX_AUTH_BODY_BYTES:
                    raise ChatGPTError("ChatGPT authentication or model-list response was too large.")
                try:
                    body = json.loads(raw)
                except (ValueError, RecursionError):
                    body = {"error": {"message": "[non-JSON body omitted]"}}
                return Reply(response.code, body, dict(response.headers))
        except (OSError, URLError):
            raise ChatGPTError("ChatGPT network error; try again later.") from None

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


def error_fields(response):
    try:
        body = response.json()
    except ValueError:
        body = {"error": {"message": "[non-JSON body omitted]"}}
    error = body.get("error", {}) if isinstance(body, dict) else {}
    if not error and isinstance(body, dict) and isinstance(body.get("response"), dict):
        error = body["response"].get("error", {})
    if isinstance(error, str):
        error = {"code": error}
    if not isinstance(error, dict):
        error = {}
    return body, error


def log_error(response, hidden=()):
    body, error = error_fields(response)
    # Sanitize errors returned to the caller; server prose must not enter the log.
    def safe(value, key=""):
        if key.lower() in {"access_token", "refresh_token", "id_token", "id_token_hint",
                           "token", "authorization", "code_verifier", "nonce", "state",
                           "email", "login_hint"}:
            return "[redacted]"
        if isinstance(value, dict):
            return {k: safe(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [safe(v) for v in value]
        if isinstance(value, str):
            value = redact(value, hidden)
            return redact_text(value)
        return value
    code = str(error.get("code", ""))
    if not re.fullmatch(r"[a-z_]{1,64}", code):
        code = "[omitted]"
    log.warning("ChatGPT HTTP %s request_id=%s code=%s", response.status_code,
                safe(response.headers.get("x-request-id", "")), code)
    return {key: safe(error.get(key)) for key in ("code", "param", "message")}


def dpapi(data: bytes, decrypt=False) -> bytes:
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if decrypt:
        function = crypt.CryptUnprotectData
        function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        ok = function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
    else:
        function = crypt.CryptProtectData
        function.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        ok = function(ctypes.byref(source), "NspireAI ChatGPT", None, None, None, 1,
                      ctypes.byref(target))
    if not ok:
        raise ChatGPTError("Cannot unlock ChatGPT credentials for this Windows user.")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel.LocalFree(target.pbData)


API_KEY_FILE = "openai-key.dat"
HOST_ID_FILE = "host-id"
API_KEY_FORMAT = re.compile(r"sk-[A-Za-z0-9_-]{16,509}")
ACCOUNT_NAME_FORMAT = re.compile(r"[0-9a-f]{64}")


class CredentialStore:
    def __init__(self, home=None, runner=subprocess.run):
        self.home = Path(home) if home is not None else default_home() / "chatgpt"
        self.lock = threading.RLock()
        self.runner = runner
        self._acl_attempted = False
        if self.home.exists():
            self._secure_folder()
        if os.name != "nt":
            warnings.warn("ChatGPT credentials use plaintext 0600 files: development only.")

    def _secure_folder(self):
        if os.name != "nt" or self._acl_attempted:
            return
        self._acl_attempted = True
        marker = self.home / ".acl-v1"
        try:
            if marker.exists():
                return
            options = dict(capture_output=True, text=True, timeout=10,
                           creationflags=subprocess.CREATE_NO_WINDOW, check=True)
            result = self.runner(["whoami", "/user", "/fo", "csv", "/nh"], **options)
            sid = next(csv.reader(result.stdout.strip().splitlines()))[1]
            if not re.fullmatch(r"S-1-(?:\d+-)*\d+", sid):
                raise ValueError("invalid user SID")
            # Replace the inherited grants with: this user and SYSTEM, inherited by files.
            self.runner(["icacls", str(self.home), "/grant:r", "*" + sid + ":(OI)(CI)F",
                         "*S-1-5-18:(OI)(CI)F", "/inheritance:r"], **options)
            marker.write_text("1\n", encoding="ascii", newline="\n")
        except Exception:
            log.warning("Could not restrict the ChatGPT credential folder permissions.")

    def _ensure_folder(self):
        self.home.mkdir(parents=True, exist_ok=True)
        self._secure_folder()

    @contextmanager
    def locked(self, timeout=30, prepare=True):
        """Hold the credentials for this thread and process. Another thread of
        this process is waited for (a browser sign-in can hold them for minutes)
        and another process for ``timeout`` seconds. ``timeout=0`` tries once and
        raises CredentialsBusy if anyone holds them. ``prepare=False`` skips
        creating and securing the folder (which can run Windows tools)."""
        if not self.lock.acquire(blocking=timeout > 0):
            raise CredentialsBusy("ChatGPT credentials are busy; try again.")
        try:
            if prepare:
                self._ensure_folder()
            deadline = time.monotonic() + timeout
            while True:
                try:
                    lock = InstanceLock(self.home / "credentials.lock")
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise CredentialsBusy("ChatGPT credentials are busy; try again.") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                lock.close()
        finally:
            self.lock.release()

    def _write(self, name, data):
        self._ensure_folder()
        fd, temporary = tempfile.mkstemp(dir=self.home, prefix=".chatgpt-")
        try:
            with os.fdopen(fd, "wb") as handle:
                os.chmod(temporary, 0o600)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.home / name)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def save_api_key(self, key: str) -> None:
        if not API_KEY_FORMAT.fullmatch(key):
            raise ValueError("Enter a valid OpenAI API key.")
        try:
            with self.locked():
                self._write(API_KEY_FILE, dpapi(key.encode("ascii")))
        except (ChatGPTError, OSError, ValueError, AttributeError):
            raise ChatGPTError("Could not save the OpenAI API key.") from None

    def load_api_key(self) -> Optional[str]:
        try:
            raw = read_bytes(self.home / API_KEY_FILE, MAX_CREDENTIAL_BLOB_BYTES)
            key = dpapi(raw, decrypt=True).decode("ascii")
            if not API_KEY_FORMAT.fullmatch(key):
                raise ValueError("invalid saved key")
            return key
        except FileNotFoundError:
            return None
        except (ChatGPTError, OSError, ValueError, AttributeError):
            raise ChatGPTError("Could not read the OpenAI API key.") from None

    def remove_api_key(self) -> None:
        try:
            with self.locked():
                (self.home / API_KEY_FILE).unlink(missing_ok=True)
        except (ChatGPTError, OSError):
            raise ChatGPTError("Could not remove the OpenAI API key.") from None

    def host_id(self):
        """Read or repair the host ID with the credentials locked."""
        try:
            host_id = read_bytes(self.home / HOST_ID_FILE, MAX_CREDENTIAL_METADATA_BYTES).decode("ascii")
            if not host_id.startswith("urn:uuid:") or uuid.UUID(host_id[9:]).urn != host_id:
                raise ValueError("invalid host ID")
        except (OSError, ValueError):
            host_id = uuid.uuid4().urn
            try:
                self._write(HOST_ID_FILE, host_id.encode("ascii"))
            except OSError:
                raise ChatGPTError("Cannot save the ChatGPT host ID; check the PC configuration.") from None
        return host_id

    def _active_name(self):
        name = read_bytes(self.home / "active", MAX_CREDENTIAL_METADATA_BYTES).decode("ascii")
        if not ACCOUNT_NAME_FORMAT.fullmatch(name):
            raise ValueError()
        return name

    def has_saved_account(self):
        return (self.home / "active").exists()

    def load(self):
        try:
            try:
                name = self._active_name()
            except FileNotFoundError:
                return {}
            raw = read_bytes(self.home / (name + ".dat"), MAX_CREDENTIAL_BLOB_BYTES)
            record = json.loads(dpapi(raw, decrypt=True) if os.name == "nt" else raw)
            self._validate_record(record)
            return record
        except (ValueError, OSError, OverflowError, RecursionError):
            raise ChatGPTError("Cannot read ChatGPT credentials; check the PC configuration.") from None

    @staticmethod
    def _validate_record(record):
        if not isinstance(record, dict) or not record.get("client_id"):
            raise ValueError("missing credential registration")
        for key in ("client_id", "subject", "issuer", "email", "ext_agent_host_id", "saved_at",
                    "access_token", "refresh_token", "id_token", "token_type"):
            if key in record and not isinstance(record[key], str):
                raise ValueError("invalid credential field")
        for key in ("expires_at", "earliest_refresh_at"):
            if key in record and (type(record[key]) not in (int, float) or not math.isfinite(record[key])):
                raise ValueError("invalid credential timestamp")
        scopes = record.get("scopes", [])
        if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
            raise ValueError("invalid credential scopes")

    def save(self, record):
        if record.get("client_id") == "dynamic_agent_client":
            raise ChatGPTError("ChatGPT registration is incomplete.")
        name = hashlib.sha256((record["client_id"] + "\0" + record.get("subject", "")).encode()).hexdigest()
        raw = json.dumps(record).encode("utf-8")
        self._write(name + ".dat", dpapi(raw) if os.name == "nt" else raw)
        self._write("active", name.encode("ascii"))

    def clear(self, record):
        record = dict(record)
        for key in ("id_token", "access_token", "refresh_token", "token_type", "expires_at",
                    "scopes", "earliest_refresh_at"):
            record.pop(key, None)
        self.save(record)

    def forget(self, *, unreadable=False):
        try:
            try:
                name = self._active_name()
            except FileNotFoundError:
                return     # (the finally below still removes saved usage)
            except (OSError, ValueError):
                if not unreadable:
                    raise
                # The pointer is damaged. Remove account records by their names.
                for path in self.home.glob("*.dat"):
                    if ACCOUNT_NAME_FORMAT.fullmatch(path.stem):
                        path.unlink(missing_ok=True)
            else:
                (self.home / (name + ".dat")).unlink(missing_ok=True)
            if unreadable:
                (self.home / HOST_ID_FILE).unlink(missing_ok=True)
            (self.home / "active").unlink(missing_ok=True)
        except (OSError, ValueError):
            raise ChatGPTError("Could not remove the ChatGPT account from this PC.") from None
        finally:
            self._forget_usage()

    def _forget_usage(self):
        """The plan usage the bridge saved for this account (bridge/usage.py)."""
        try:
            (self.home.parent / "cache" / USAGE_FILE).unlink(missing_ok=True)
        except OSError:
            log.warning("Could not remove the saved plan usage.")


class AuthAttempt:
    def __init__(self, record, host_id, redirect_uri):
        self.record = dict(record)
        self.host_id, self.redirect_uri = host_id, redirect_uri
        self.state, self.nonce, self.verifier = (secrets.token_urlsafe(32) for _ in range(3))

    def url(self, include_id_token=True):
        params = dict(client_id=self.record.get("client_id", "dynamic_agent_client"),
                      ext_agent_host_id=self.host_id, response_type="code",
                      redirect_uri=self.redirect_uri, scope=SCOPES, resource=RESOURCE,
                      state=self.state, nonce=self.nonce, code_challenge_method="S256",
                      code_challenge=base64.urlsafe_b64encode(hashlib.sha256(
                          self.verifier.encode("ascii")).digest()).decode("ascii").rstrip("="))
        if self.record.get("client_id"):
            if include_id_token and self.record.get("id_token"):
                params["id_token_hint"] = self.record["id_token"]
            if self.record.get("email"):
                params["login_hint"] = self.record["email"]
        else:
            params["agent_name_hint"] = "NspireAI"
        return AUTHORIZE + "?" + urlencode(params)

    def callback(self, params):
        if not secrets.compare_digest(params.get("state", ""), self.state):
            raise ChatGPTError("ChatGPT sign-in state mismatch; start sign-in again.")
        if params.get("error"):
            raise ChatGPTError("ChatGPT sign-in cancelled." if params["error"] == "access_denied"
                               else "ChatGPT sign-in failed; start sign-in again.")
        saved = self.record.get("client_id")
        issued = params.get("client_id") or saved
        if saved and issued != saved:
            raise ChatGPTError("ChatGPT sign-in returned a different client id.")
        if not issued or issued == "dynamic_agent_client":
            raise ChatGPTError("ChatGPT registration is incomplete; start sign-in again.")
        if not params.get("code"):
            raise ChatGPTError("ChatGPT sign-in returned no code.")
        return issued, params["code"]


class ChatGPTAuth:
    def __init__(self, store=None, http=None, clock=time.time, timeout=45, sleep=time.sleep):
        self.store = store if store is not None else CredentialStore()
        self.http = http if http is not None else HTTP(timeout)
        self.clock = clock
        self.sleep = sleep

    def configuration(self):
        response = self.http.get(ISSUER + "/.well-known/openid-configuration")
        if response.status_code != 200:
            log_error(response)
            raise ChatGPTError("ChatGPT identity configuration is unavailable.")
        config = response.json()
        for key in ("jwks_uri", "revocation_endpoint"):
            url = urlsplit(config.get(key, ""))
            if url.scheme != "https" or url.netloc != "auth.openai.com":
                raise ChatGPTError("Invalid ChatGPT identity configuration.")
        return config

    def validate_id_token(self, token, client_id, nonce=None):
        try:
            import jwt
        except ImportError:
            raise ChatGPTError("Install bridge requirements on the PC before ChatGPT sign-in.") from None
        config = self.configuration()
        response = self.http.get(config["jwks_uri"])
        if response.status_code != 200:
            log_error(response)
            raise ChatGPTError("ChatGPT signing keys are unavailable.")
        try:
            header = jwt.get_unverified_header(token)
            keys = [k for k in response.json()["keys"] if k.get("kid") == header.get("kid")]
            if len(keys) != 1 or header.get("alg") != "RS256":
                raise ValueError()
            key = jwt.PyJWK.from_dict(keys[0], algorithm="RS256").key
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=client_id,
                                issuer=ISSUER, options={"require": ["exp", "iss", "aud", "sub"],
                                    "verify_exp": False, "verify_iat": False, "verify_nbf": False})
            if claims["exp"] <= self.clock() or not claims["sub"]:
                raise ValueError()
            if claims.get("nbf", 0) > self.clock():
                raise ValueError()
            if nonce is not None and claims.get("nonce") != nonce:
                raise ValueError()
            return claims
        except Exception:
            raise ChatGPTError("ChatGPT identity validation failed; start sign-in again.") from None

    def _tokens(self, previous, result):
        try:
            updated = dict(previous)
            for key in ("access_token", "refresh_token", "token_type"):
                if not isinstance(result[key], str) or not result[key]:
                    raise ValueError()
                updated[key] = result[key]
            if result["token_type"].lower() != "bearer":
                raise ValueError()
            lifetime = float(result["expires_in"])
            if not math.isfinite(lifetime) or lifetime <= 0:
                raise ValueError()
            updated["expires_at"] = self.clock() + lifetime
            # OAuth lets a refresh omit `scope` when the grant is unchanged;
            # a first exchange without it grants nothing (fail closed).
            updated["scopes"] = (result["scope"].split() if isinstance(result.get("scope"), str)
                                 else list(previous.get("scopes", [])))
            updated["saved_at"] = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
            updated.pop("earliest_refresh_at", None)
            if result.get("earliest_refresh_at") is not None:
                value = result["earliest_refresh_at"]
                try:
                    updated["earliest_refresh_at"] = float(value)
                except ValueError:
                    updated["earliest_refresh_at"] = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
            if result.get("id_token"):
                updated["id_token"] = result["id_token"]
            return updated
        except (KeyError, ValueError, TypeError):
            raise ChatGPTError("ChatGPT returned incomplete credentials; sign in again.") from None

    def exchange(self, attempt, params):
        issued, code = attempt.callback(params)
        response = self.http.post(TOKEN, data=dict(grant_type="authorization_code", client_id=issued,
            code=code, code_verifier=attempt.verifier, redirect_uri=attempt.redirect_uri, resource=RESOURCE))
        if response.status_code != 200:
            log_error(response, (code, attempt.verifier, attempt.nonce, attempt.state,
                *(attempt.record.get(k) for k in ("access_token", "refresh_token", "id_token"))))
            raise ChatGPTError("ChatGPT code exchange failed; start sign-in again.")
        result = response.json()
        claims = self.validate_id_token(result.get("id_token", ""), issued, attempt.nonce)
        if attempt.record.get("subject") and attempt.record["subject"] != claims["sub"]:
            raise ChatGPTError("ChatGPT sign-in selected a different account.")
        record = self._tokens(dict(email=claims.get("email", ""), issuer=ISSUER,
            subject=claims["sub"], client_id=issued, ext_agent_host_id=attempt.host_id), result)
        self.store.save(record)
        return record

    def credentials(self, force=False, rejected_token=None, *, expected_account=None):
        with self.store.locked():
            record = self.store.load()
            if expected_account is not None and (record.get("client_id"), record.get("subject")) != expected_account:
                raise ChatGPTError(ACCOUNT_CHANGED)
            if not record.get("refresh_token") or not record.get("access_token"):
                raise ChatGPTError("ChatGPT is not signed in. " + SIGNIN)
            if DIRECT_SCOPE not in record.get("scopes", []):
                raise ChatGPTError("ChatGPT plan use isn't enabled. " + SIGNIN)
            due = record.get("expires_at", 0) - self.clock() < 300
            due |= bool(record.get("earliest_refresh_at") and self.clock() >= record["earliest_refresh_at"])
            # Another process may already have replaced the rejected bearer.
            if rejected_token and rejected_token != record["access_token"]:
                return record
            if not (force or due):
                return record
            response = self.http.post(TOKEN, data=dict(grant_type="refresh_token",
                client_id=record["client_id"], refresh_token=record["refresh_token"], resource=RESOURCE))
            if response.status_code != 200:
                error = log_error(response, (record["access_token"], record["refresh_token"], record.get("id_token")))
                code = error.get("code")
                if code in TERMINAL_REFRESH:
                    self.store.clear(record)
                    raise ChatGPTError("ChatGPT sign-in was rejected; sign in again on the PC")
                if code == "invalid_client":
                    raise ChatGPTError("ChatGPT client configuration is invalid; check the PC setup.")
                raise ChatGPTError("ChatGPT refresh unavailable; try again later.")
            result = response.json()
            if result.get("id_token"):
                claims = self.validate_id_token(result["id_token"], record["client_id"])
                if claims["sub"] != record["subject"]:
                    raise ChatGPTError("ChatGPT refresh returned a different account.")
            updated = self._tokens(record, result)
            self.store.save(updated)
            if DIRECT_SCOPE not in updated["scopes"]:
                raise ChatGPTError("ChatGPT plan use isn't enabled. " + SIGNIN)
            return updated

    def signout(self):
        with self.store.locked():
            try:
                record = self.store.load()
            except ChatGPTError:
                self.store.forget(unreadable=True)
                return False
            confirmed = not record.get("refresh_token")
            try:
                if record.get("refresh_token"):
                    endpoint = self.configuration()["revocation_endpoint"]
                    for attempt in range(3):
                        try:
                            response = self.http.post(endpoint, data=dict(token=record["refresh_token"],
                                token_type_hint="refresh_token", client_id=record["client_id"]))
                            confirmed = response.status_code == 200
                            if confirmed:
                                break
                            log_error(response, tuple(record.get(k) for k in
                                                      ("access_token", "refresh_token", "id_token")))
                            if not 500 <= response.status_code < 600:
                                break
                        except (ChatGPTError, OSError, URLError):
                            pass
                        if attempt < 2:
                            self.sleep((1, 3)[attempt])
            except Exception:
                confirmed = False
            finally:
                self.store.forget()
            return confirmed

    def signin(self, opener=None, output=print, timeout=180):
        if opener is None:
            import webbrowser
            opener = webbrowser.open
        # Hold the same process/file lock as refresh through the entire flow.
        with self.store.locked():
            result = {}
            auth = self

            class Callback(BaseHTTPRequestHandler):
                def setup(self):
                    super().setup()
                    self.rfile.close()
                    end = min(deadline, time.monotonic() + CALLBACK_READ_SECONDS)
                    self.rfile = BufferedReader(DeadlineReader(self.connection, end, time.monotonic))
                    self.connection.settimeout(CALLBACK_READ_SECONDS)

                def log_message(self, *args):
                    pass    # request URLs contain authorization codes

                def do_GET(self):
                    try:
                        parts = urlsplit(self.path)
                    except ValueError:
                        self.send_error(400)
                        return
                    if parts.path != "/auth/callback":
                        self.send_error(404)
                        return
                    query = parse_qs(parts.query, keep_blank_values=True)
                    state = query.get("state", [""])
                    if (len(state) != 1 or not state[0].isascii()
                            or not secrets.compare_digest(state[0], attempt.state)):
                        self.send_error(400, "Invalid ChatGPT callback state")
                        return
                    if any(len(v) != 1 for v in query.values()):
                        self.send_error(400, "Invalid ChatGPT callback")
                        return
                    try:
                        result["record"] = auth.exchange(attempt, {k: v[0] for k, v in query.items()})
                        message, status = "Signed in, you can close this tab", 200
                    except Exception as exc:
                        error = exc if isinstance(exc, ChatGPTError) else ChatGPTError("ChatGPT sign-in failed.")
                        result["error"] = error
                        message, status = str(error), 400
                    body = ("<!doctype html><title>NspireAI</title><p>" + html.escape(message) + "</p>").encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            try:
                server = HTTPServer(("127.0.0.1", 1455), Callback)
            except OSError:
                server = HTTPServer(("127.0.0.1", 0), Callback)
            with server:
                attempt = AuthAttempt(self.store.load(), self.store.host_id(),
                    f"http://127.0.0.1:{server.server_port}/auth/callback")
                output(attempt.url(include_id_token=False))
                opener(attempt.url())
                deadline = time.monotonic() + timeout
                while not result and time.monotonic() < deadline:
                    server.timeout = max(0, deadline - time.monotonic())
                    server.handle_request()
            if "error" in result:
                raise result["error"] from None
            if "record" not in result:
                raise ChatGPTError("ChatGPT sign-in timed out; start sign-in again.")
            return result["record"]
