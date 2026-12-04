# NspireAI privacy

This describes the checked-in Windows host and desktop app. The default data
folder is `%APPDATA%\NspireAI`; `NSPIREAI_HOME` can move it. NspireAI has no
application telemetry or analytics sender in `bridge/`, `desktop/`, or
`scripts/win/`. Local calculator link diagnostics called "telemetry" in the
code are device status, not an upload to an analytics service.

## Model requests

When you submit a question, the ChatGPT sign-in backend sends it to
`https://api.openai.com/v1/responses` using your own OAuth grant. It also asks
that service for the models available to your account. Requests include:

- The effective system instructions: the built-in prompt or
  `NSPIREAI_SYSTEM_PROMPT` replacement, plus `NSPIREAI_EXTRA_PROMPT` (Settings'
  extra instructions). An empty, `none`, or `off` system prompt disables these
  instructions.
- The selected context pack's extracted text as additional system instructions,
  with the pack name, file/page markers and reference instructions. Extraction
  includes text from PDF, text and Markdown files, not embedded figures or
  images. The default extraction limit is 240,000 characters, adjustable with
  `NSPIREAI_PACK_MAX_CHARS`; the truncation note and instruction wrapper add
  characters beyond that limit. This is separate from the chat history cap and is
  sent again with each question using that pack.
- Recent user and assistant messages selected by `bridge/sessions.py`'s
  `context_messages`: at most 24,000 content characters by default, counting
  the newly stored question. It works backward from the latest message,
  stops when the next message would exceed the cap, and drops initial assistant
  messages. A single oversized latest user message is truncated to the cap.
  The newest quick command, when present, replaces that last message with its
  expanded prompt after this selection and can exceed the cap.
- The selected model and reasoning setting, `stream:true`, and `store:false`.
  A calculator setting of off or no tag uses the PC's `CHATGPT_REASONING`,
  which defaults to high. Low is sent as low and high/max as high; a PC default
  of off sends no reasoning setting. Unsupported reasoning can be retried
  without it.
- When web tools are enabled, tool definitions, model tool calls, and returned
  search snippets or fetched page text in follow-up requests.

`store:false` is a request setting; it is not a promise that OpenAI keeps no
service/security records. OpenAI's account and service policies also apply.

The desktop app stores the key from Settings → Advanced in
`%APPDATA%\NspireAI\chatgpt\openai-key.dat` by default. Windows DPAPI protects
it for the current Windows user, and it uses the same folder permissions as
the ChatGPT credentials. The app passes the key to the bridge process at
launch. The bridge uses it for requests to OpenAI with your selected model.
Settings → Advanced → Remove deletes the saved key. If the bridge is running,
restart it to apply the change. The desktop API key backend uses the model's
default reasoning and sends no web tool definitions.

Calculator-page requests send the selected chat's prepared history and
system instructions, including extra instructions and selected context-pack
text when present. The legacy plain-text path keeps and sends its own in-memory
conversation without the page host's 24,000-character history cap. The
Responses backend explicitly sets `store:false`. The chat-completions
implementation also sends output-token limits, supported reasoning settings,
and tool results when used by the page host. It uses the provider's `store`
default. The command-line backend can use `OPENAI_API_KEY` and a custom
`OPENAI_BASE_URL`. With a custom URL, that provider receives the requests.
Echo mode does
not send model requests, though its explicit search/open commands can use web
tools when enabled.

## ChatGPT sign-in

See [Sign in with ChatGPT](https://github.com/InxlingGamer/NspireAI/blob/main/docs/chatgpt-sign-in.md) for the preview's availability,
plan usage, credential protection, usage limits and sign-out instructions.

Sign-in opens `auth.openai.com` in your browser, using OAuth authorization code
flow with PKCE, state and nonce checks and ID-token signature validation. The
temporary callback server listens on `127.0.0.1:1455`, or another loopback port
if that port is unavailable. Tokens are exchanged/refreshed with
`auth.openai.com`; discovery, signing keys and revocation also use that host.
The browser's own sign-in cookies and history are managed by the browser.

On Windows, credentials are encrypted with DPAPI for the Windows user in
`%APPDATA%\NspireAI\chatgpt\<sha256(client_id + NUL + subject)>.dat`.
The encrypted record includes access, refresh and ID tokens, token type,
expiry/refresh times, granted scopes, email, issuer, subject, client ID and
the generated agent host ID. That folder also contains `active` (the selected
record's hash), `host-id` (a generated UUID), and a credentials lock file.
The host ID is sent during OAuth registration/sign-in. Non-Windows development
uses plaintext credential records with mode 0600 instead of DPAPI.
Signing out attempts token revocation and deletes the selected credential
record and its `active` pointer. The next sign-in registers a new client.
The generated host ID, local chats and any other stored account records remain
on the PC.

## Web tools

Web search sends the model's search query to a search provider. It can contain
parts of your question, history or context material. The provider sees the
query, your network address and HTTP request metadata. By default, calculator
searches try `ddgs` first, which may contact the search engines it uses, then
DuckDuckGo's HTML search (`html.duckduckgo.com`) and Bing (`www.bing.com`).
`NSPIREAI_DDGS_BACKEND` selects the ddgs engines for calculator searches and
the standalone search command. Set `NSPIREAI_SEARCH_PROVIDER` to `duckduckgo`
or `bing` to use just that provider. For HTML requests, the bridge checks the
web setting before connecting and again before sending the request.

The inspected ddgs 9.16.1 text-engine registry enables Brave
(`search.brave.com`), DuckDuckGo (`html.duckduckgo.com`), Grokipedia
(`grokipedia.com`), Mojeek (`www.mojeek.com`), Startpage (`www.startpage.com`),
Wikipedia (`<language>.wikipedia.org`, English by default), and Yahoo
(`search.yahoo.com`). Auto selection may contact multiple providers. The
installed dependency version and engine configuration determine the actual
set; disabled engine modules are not evidence of an active request.

The model can fetch public HTTP(S) URLs supplied by you or returned by search,
including their redirects. Those sites receive the URL/path/query, your IP
address and HTTP metadata. NspireAI sends returned snippets/page text back to
the model service. It does not send your whole chat directly to those sites.
URL parameters themselves may contain private information. Local/private IP
destinations and non-default HTTP(S) ports are rejected by the page fetcher.

Turn web tools off with **menu, 7** on the calculator, or set `NSPIREAI_WEB=0`
before starting the bridge. Settings also offers a web switch while stopped.
`NSPIREAI_WEB=0` prevents web tools from loading, even if `settings.json` has
web enabled. With tools loaded, menu 7 controls the saved web setting.
Disabling web tools does not
disable model requests.

## Local files and logs

The following stay on the PC unless used in a request as described above or
you choose to share them:

- `sessions/`: chat index, titles, timestamps, pack selection, questions,
  answers and command/reasoning tags. The disk history is not limited by the
  model context cap.
- `context/`: imported context pack documents; `cache/context-text.json`:
  extracted text and file information; `cache/context-words.json`: words and
  frequency information extracted for suggestions.
- `cache/en-base-words.json`: the local English suggestions cache, built from
  the installed wordfreq library and keyed by its version. It is never uploaded.
- `words-user.json`: learned words/frequencies from submitted questions.
- `cache/usage.json`: the last plan usage that ChatGPT reported with a response
  (percent used, window length and reset time for each limit), when NspireAI
  last hit the usage limit, and a 16-character one-way key of the signed-in
  account so another account's numbers are not shown. It holds no account IDs
  or tokens, and NspireAI makes no extra request to get these numbers.
  Forget account deletes it.
- `env`: settings, extra instructions and command-line provider options;
  `NSPIREAI_ENV` can put this file elsewhere. It is plain text, not DPAPI encrypted.
- `settings.json`, `app.json`: bridge/web and desktop preferences;
  optional `commands.json`: your quick-command prompts;
  `chatgpt/`: protected sign-in state and the optional protected OpenAI API key.
- `bridge.log`, rotated `bridge.log.old`: bridge stdout/stderr and launch
  markers. They contain startup/USB/helper lifecycle, frame opcodes, request
  and conversation IDs, byte counts, timings, errors and tracebacks.
  Check calculator logs the reported device and software details and whether
  the Ndless and NspireAI files were found.
  HELLO and heartbeat diagnostics include known numeric fields with bounded
  values. An unknown menu action produces a generic warning.
  OAuth error logs include the HTTP status, a redacted request ID, and a
  diagnostic code. The OAuth response body is kept out of the log. Other
  exceptions can contain service-returned content, paths or filenames. Web
  redirect entries record the HTTP status. Renderer debug logs can include
  text or formulas when debug logging is enabled. Dependency
  warnings/errors can also enter stderr. Review logs before sharing them.
- Local process/control state such as `bridge.port`, `bridge.token`, locks,
  `app-bridge.json` and temporary cancellation flags. The control token
  authorizes the local bridge control endpoint; it is not an OpenAI token.

Context-pack PDFs are parsed locally with PyMuPDF. Only add documents you
trust, since a crafted PDF page can use a lot of memory or time while it is read.

The desktop's Copy diagnostics command copies status/build information, paths
and the last 200 log lines to the clipboard. It does not upload them. Opening
Source code opens GitHub in your browser. Build/development tools can contact
GitHub or package indexes when you explicitly run those tools; this is separate
from running the distributed app.

## Delete your data

Close the calculator page with Esc, sign out in the desktop app if you want to
attempt remote token revocation, then quit NspireAI from the tray. Delete
`%APPDATA%\NspireAI` (or your `NSPIREAI_HOME`), any separately configured
`NSPIREAI_ENV` file, the extracted app folder, and its desktop/Start menu
shortcuts. Empty the Recycle Bin if you deleted context packs through the app.
Remove any copies of source documents, exported diagnostics, clipboard content
or backups you no longer want; source documents imported from elsewhere are
not erased by deleting NspireAI's copy. Local deletion does not delete data
already received by OpenAI or search/fetched-page providers, or browser
cookies/history. Manage those through the respective service or browser.
