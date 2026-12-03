#!/usr/bin/env python3
"""Host-only ChatGPT plan sign-in and standalone verification."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge.chatgpt_auth import ChatGPTAuth, ChatGPTError, DIRECT_SCOPE
from bridge.chatgpt_backend import ChatGPTPlanBackend


def show_authorize_url(url):
    # The browser receives the retained ID-token hint; terminal output must not.
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "id_token_hint"]
    print(urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), "")), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("signin", "signout", "status", "models"):
        commands.add_parser(command)
    commands.add_parser("ask").add_argument("text")
    args = parser.parse_args(argv)
    auth = ChatGPTAuth()
    try:
        if args.command == "signin":
            record = auth.signin(output=show_authorize_url)
            print("Signed in. Plan usage " + ("enabled." if DIRECT_SCOPE in record["scopes"] else "disabled."))
        elif args.command == "signout":
            print("Signed out." if auth.signout() else
                  "Signed out on this PC. ChatGPT didn't confirm the sign-out; to be sure, "
                  "disconnect NspireAI in ChatGPT settings.")
        elif args.command == "status":
            with auth.store.locked():
                record = auth.store.load()
            expiry = record.get("expires_at")
            print(json.dumps(dict(signed_in=bool(record.get("refresh_token")), email=record.get("email"),
                client_id_present=bool(record.get("client_id")),
                plan_usage_enabled=DIRECT_SCOPE in record.get("scopes", []),
                token_expiry=datetime.fromtimestamp(expiry, timezone.utc).isoformat() if expiry else None), indent=2))
        else:
            backend = ChatGPTPlanBackend(auth=auth, on_delta=lambda text: print(text, end="", flush=True))
            if args.command == "models":
                for model in backend.list_models():
                    print(model["display_name"] + "\t" + model["slug"])
            else:
                backend.complete([{"role": "user", "content": args.text}])
                print()
    except ChatGPTError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
