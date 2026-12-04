# Sign in with ChatGPT

NspireAI uses OpenAI's Sign in with ChatGPT path for open-source and locally
hosted apps. It is a public OAuth client: it does not ship a client secret.
The first sign-in uses `dynamic_agent_client` for dynamic registration. OpenAI
issues an `oaiapp_...` client ID, which NspireAI saves per account and reuses.

Sign-in uses the authorization code flow with PKCE S256, state and nonce
checks, and ID-token signature validation. The loopback callback is
`http://127.0.0.1:1455/auth/callback`. If port 1455 is busy, NspireAI falls
back to a random loopback port. The requested scopes are
`openid profile email offline_access resource.invoke chatgpt.tokens.use.direct`.
Questions go to `https://api.openai.com/v1/responses` with `store: false` and
`stream: true`. NspireAI keeps local chat history; `store: false` concerns
the Responses request, not local history.

## Preview status, checked 2026-12-03

OpenAI's documentation describes this path for "open-source and locally hosted
apps". A paid or remotely hosted app must use OpenAI's interest form instead.
No registration, waitlist or approval step is described for the open-source
path, beyond the dynamic client registration during sign-in. This is a preview
and its requirements and availability may change.

References:

- [Open-source and locally hosted apps](https://developers.openai.com/siwc/token-sharing-open-source)
- [Preview limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)
- [UI and UX guidelines](https://developers.openai.com/siwc/ui-ux-guidelines)

## Plans and usage

ChatGPT Plus is tested with NspireAI. OpenAI does not list eligible plans;
other plans are untested. Please report results with other plans in an issue.
Plus has a five-hour usage limit shared across all apps that use the plan.
OpenAI says this limit does not apply to Pro. Review usage and app limits at
[ChatGPT usage settings](https://chatgpt.com/settings/usage).

Choose **Continue with ChatGPT** in Home or Settings. When plan use is enabled,
NspireAI shows **Using ChatGPT plan** and a **Manage usage** link. The welcome
notice appears once, when plan use is first enabled in this app installation.
If consent was declined or the required scope is missing, choose
**Continue with ChatGPT** again to enable plan use.

When ChatGPT reports a usage limit, NspireAI keeps the signed-in identity
visible, shows **Usage limit reached**, and offers **Manage usage** as the
primary action. The bridge pauses requests that use the plan for 60 seconds;
after that it tries the next question normally. This pause is a local request
throttle, not an estimate of when the plan limit resets. A successful answer
clears the warning.

## Credentials and sign-out

Credentials live in `%APPDATA%\NspireAI\chatgpt\`. On Windows they are
DPAPI-encrypted for the current Windows user. NspireAI applies an owner-only
folder ACL allowing the current user and SYSTEM, with permissions inherited
by files. Applying this ACL is best effort: if Windows rejects the change,
NspireAI logs a warning and sign-in remains available. Non-Windows development
uses plaintext credential files with mode 0600.

Choose **Sign out** in Settings (from a source checkout you can also run
`bridge\.venv\Scripts\python.exe scripts\chatgpt.py signout`). NspireAI asks
OpenAI's discovered revocation endpoint to revoke the refresh token. Network
failures and server errors are retried twice, after 1 and 3 seconds, while
the token is still available. NspireAI then deletes the selected account's local
record, including its tokens, client registration and account identity. The
next sign-in starts a fresh registration and lets you choose any eligible
ChatGPT account. NspireAI keeps the generated host ID and local chats. If remote
revocation is not confirmed, NspireAI tells you to disconnect the app in
ChatGPT settings. If credentials leak or are compromised, disconnect NspireAI
in ChatGPT settings.

Temporary network or infrastructure failures do not erase credentials. If a
request or refresh confirms a revoked or disconnected session, NspireAI stops
using those tokens and asks you to sign in again. Tokens and authorization
URL secrets are redacted from auth logs and copied diagnostics; diagnostics
also redact email addresses and the Windows home-folder path.

## Features available in the preview

The preview does not provide image generation, file upload or hosted tools.
NspireAI uses its own web-search function tools when web search is enabled.
See [Privacy](PRIVACY.md) for request contents, local storage and web-search
data handling.
