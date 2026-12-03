# Building NspireAI on Windows

Native MSYS2 build, no Docker or WSL. Verified 2026-10-23 on Windows 10 with
MSYS2 UCRT64, arm-none-eabi-gcc 16.2.0 and newlib 4.6.

## Prerequisites (once)

Install [MSYS2](https://www.msys2.org/) to `C:\msys64`, then in an MSYS2 shell:

```sh
pacman -S --needed mingw-w64-ucrt-x86_64-arm-none-eabi-toolchain \
  mingw-w64-ucrt-x86_64-boost mingw-w64-ucrt-x86_64-gcc make git patch
```

## Desktop release build

Use Windows x64 and CPython 3.12. Release builds install the tested packages with:

```bat
python -m pip install --require-hashes -r scripts\win\requirements-lock.txt
```

To regenerate the lock, freeze the tested `app-build` environment and run pip-tools
in a separate throwaway environment. Keep pip-tools out of the build environment
because its installed packages feed the license inventory. From the repo root:

```bat
mkdir var\lock
app-build\.venv\Scripts\python.exe -m pip freeze > var\lock\build-freeze.txt
app-build\.venv\Scripts\python.exe -m venv var\lock\lock-tools
var\lock\lock-tools\Scripts\python.exe -m pip install pip-tools==7.7.0
var\lock\lock-tools\Scripts\pip-compile.exe --generate-hashes --allow-unsafe --strip-extras --cache-dir var/lock/piptools-cache --index-url https://pypi.org/simple --constraint var/lock/build-freeze.txt --output-file scripts/win/requirements-lock.txt scripts/win/requirements-build.txt --pip-args "--no-cache-dir --retries 0 --timeout 20"
```

Verify the new lock in a second fresh venv with the same `--require-hashes` install
command before building. The lock targets Windows x64 / CPython 3.12.

Build the release from a clean working tree. Run `scripts\win\build-calc.cmd page`
to build `nspire_ai.tns` and write `nspire_ai.tns.stamp` beside it. The release
build checks the SHA-256 of the page sources and the `.tns` against this stamp.
It also recompiles the Java helper from source with `javac --release 22` and
the installed TI libraries. Set `NSPIRE_JAVAC` or `JAVA_HOME` if the compiler
cannot be discovered automatically.

Publish `v<VERSION>` on the public source repository at the exact build commit,
then run `app-build\.venv\Scripts\python.exe scripts\win\build-app.py`.
For a local release ZIP before the public tag can be verified, add
`--allow-unpublished-tag`. Publish a ZIP only after the public tag points to its
build commit. Development builds still use `--dev`.

## Calculator build

```bat
scripts\win\build-calc.cmd          :: page and osdump probe
scripts\win\build-calc.cmd page
```

The first run clones Ndless (pinned revision) into
`%LOCALAPPDATA%\NspireAI\ndless` and builds the SDK (a few minutes). The SDK
sits outside the repository because its wrapper scripts break on paths with
spaces. Every built `.tns` is printed with its sha256 and size.

## Differences from upstream's Docker build

| Item | Docker (upstream) | Windows |
| --- | --- | --- |
| Compiler | Debian arm-none-eabi-gcc 12.2, newlib 3.3 | MSYS2 arm-none-eabi-gcc 16.2, newlib 4.6 |
| Linking | `nspire-gcc -fuse-ld=gold` runs the SDK's `arm-none-eabi-ld.gold` script | `scripts/win/bin/nspire-ld` runs that script directly (a native gcc cannot execute a shell script) and passes gcc's library dirs |
| Allocator | libsyscalls' `_malloc_r` family wins | forced with `-u` (newlib 4 would otherwise link its own `_sbrk` allocator too) |
| `_fini` | not referenced | empty weak stub (`scripts/win/stubs.S`); newlib 4 references it from `__libc_fini_array`, which only runs on `exit()` |
| Symlinks in Ndless | real symlinks | copied files (Git for Windows checks them out as text) |

Page allocation: 50,385 bytes (upstream Debian build: about 50,224), budget
60,000. Check with `py -3 scripts/check-page-memory-budget.py src/page/nspire_ai.tns`
and `py -3 scripts/check-page-syscalls.py`.

## Running the bridge on Windows

The host runs on Windows 10/11 with `py -3` (Python 3.12) and the Java runtime
bundled with TI-Nspire CX CAS Student Software. No MSYS2, bash or WSL is used
at runtime. The calculator build prerequisites above are separate.

Close **TI-Nspire CX CAS Student Software.exe** first: on Windows it owns the
USB device exclusively. The bridge refuses to start while it is running.
From the repository directory:

```bat
scripts\win\run-bridge.cmd echo
```

The launcher waits for a present `VID_0451&PID_E022` handheld on any port/hub;
`NSPIRE_USB_WAIT_SECONDS=30` bounds that wait (default 0 waits indefinitely).
`NSPIRE_SKIP_USB_GATE=1` bypasses only enumeration for host testing, never the
Student Software exclusion. A read-only standalone probe is available as
`py -3 scripts\probe-nspire-usb.py --json`.

TI is located through `NSPIRE_TI_HOME`, then the default
`C:\Program Files\TI Education\TI-Nspire CX CAS Student Software`, then the
64/32-bit HKLM uninstall registry. An invalid explicit override is an error.
The helper always runs in TI's `lib` directory because its native library
loads `./connectors`; the bundled `jre\bin\java.exe` is the default runtime
(`NSPIRE_HOST_JAVA` can override it).

Helper classes live in `bridge\nspire-navnet-helper\build` (override with
`NSPIRE_NAVNET_JAVA_HELPER`). Missing or stale classes are compiled with
`--release 22` when a JDK compiler is available. Discovery checks
`NSPIRE_JAVAC`, `JAVA_HOME\bin\javac.exe`, PATH, then Eclipse Adoptium JDKs
under Program Files. For this machine, an explicit compiler can be selected:

```bat
set "NSPIRE_JAVAC=C:\Program Files\Eclipse Adoptium\jdk-25.0.4.101-hotspot\bin\javac.exe"
```

Without a compiler, existing prebuilt helper classes are used, even if older
than the sources. With neither, startup gives a clear error. No Java/NavNet
logic, protocol framing, keepalive intervals or BYE/IDLE timings were changed.
The Windows proxy starts its own RemoteNavnetServer; there is no RMI prestart.
Cleanup preserves preexisting servers and only stops new matching JVMs in this
helper's process ancestry, using PowerShell CIM (no WMIC or added dependency).
Normal shutdown closes helper stdin, waits for Java, and then cleans up its
server. Use Ctrl+C, Ctrl+Break, `pagectl.py stop`, or `NavNetBridge.stop()`;
forcibly killing Python bypasses that cleanup.

The bridge watches the Windows Java helper's RemoteNavnetServer process and
restarts the helper if that server dies or helper stdout ends. After helper
shutdown and owned-server cleanup it waits 10 s, backing off to 20, 40, then
60 s on repeated failures (reset by `NODE 1` or five minutes of uptime).
Student Software blocks each retry until it closes; stopping interrupts the
wait. Status includes `helper_restarts` (successful replacement launches) and
`helper_state` (`running` or `restarting`). Sessions and the page host survive;
an open page becomes `silent` with age and only BYE reports it `closed`.

Windows configuration and sessions use `%APPDATA%\NspireAI`, with
`NSPIREAI_HOME` overriding the whole location. The env file defaults to
`%APPDATA%\NspireAI\env` (`NSPIREAI_ENV` overrides it); it is parsed as
KEY=VALUE data, never executed. Quoted values may contain spaces. Existing
rendering/model/IME dependencies are listed in `bridge\requirements.txt`;
no new dependencies are needed for Windows hosting. Echo can run with the
standard library and falls back to plain text without rendering dependencies.
To capture console logs in the same home directory from cmd.exe:

```bat
mkdir "%APPDATA%\NspireAI" 2>nul
scripts\win\run-bridge.cmd echo >> "%APPDATA%\NspireAI\bridge.log" 2>&1
```

A second launch requests an authenticated clean stop, waits up to 30 seconds
for ownership release, and allows 8 seconds for TI runtime settling.
Takeover respects an open/silent page by default; close it with Esc first, or
set `NSPIREAI_FORCE_TAKEOVER=1` to force the stop with a warning.
`NSPIREAI_NO_TAKEOVER=1` refuses instead (exit 75). An unreachable/stale control
endpoint never authorizes killing arbitrary PIDs. An OS-owned byte lock is
released automatically on process exit; its persistent file is harmless.
Unlike the macOS launcher, Windows never opens the TI desktop application,
uses no Rosetta and does not broadly kill helper/server command lines.

Control uses a random TCP port bound only to `127.0.0.1`. The port is written
to `<home>\bridge.port`; every JSON-line request must include the random
`<home>\bridge.token` value. Keep these files private. Unix continues to use
`bridge.sock`. The same client reads the correct endpoint automatically:

```bat
py -3 scripts\pagectl.py status
py -3 scripts\pagectl.py stop
```

Windows host tests (no calculator or real helper required):

```bat
py -3 -m unittest discover -s bridge -p "test_*.py"
```

Host-only tests cannot verify a calculator round trip. Hardware startup,
reconnect, long idle and page-close tests remain the reviewer's responsibility.

## ChatGPT backend

This host backend uses Sign in with ChatGPT and the account's granted ChatGPT
plan usage. It never uses `OPENAI_API_KEY`, falls back to API billing, or reads
ChatGPT conversations. It is **untested against real OpenAI accounts** until
the user performs sign-in and standalone verification. Eligibility and model
availability are determined by OpenAI.

From the repository root, install the requirements, then sign in:

```bat
bridge\.venv\Scripts\python.exe -m pip install -r bridge\requirements.txt
bridge\.venv\Scripts\python.exe scripts\chatgpt.py signin
bridge\.venv\Scripts\python.exe scripts\chatgpt.py status
bridge\.venv\Scripts\python.exe scripts\chatgpt.py models
bridge\.venv\Scripts\python.exe scripts\chatgpt.py ask "Say hello in one short sentence."
```

`signin` starts a listener at `127.0.0.1:1455/auth/callback` (or a free port
if 1455 is busy), prints the authorization URL, and opens the system browser.
Complete sign-in there within three minutes. On returning sign-in the browser
receives the saved ID-token hint; the printed URL omits that secret hint and
may show the account selector instead. Do not save or share authorization URLs.
`status` is local only. `models` makes an authenticated network request and
prints display names and slugs. `ask` sends one standalone question and prints
text deltas as they arrive; only a completed stream counts as success.

After standalone verification, the user can start the normal USB bridge with:

```bat
scripts\win\run-bridge.cmd chatgpt
```

Select a model with `CHATGPT_MODEL=<listed-slug>` in the existing host env file
or environment. The first visible model in server order is the default, also
used if the configured slug is unavailable. Model lists are cached for the run
and refreshed on account change. System text becomes Responses `instructions`;
history is sent in full with `store:false` and `stream:true`. Web tools use the
existing bounded tool loop. Low/high/max thinking map to low/high/high. The
page opens at "off" every time, so off (or no tag) uses the PC default
`CHATGPT_REASONING` (`off`, `low` or `high`; default **high**, chosen
2026-10-23 for exact multi-step math such as backprop and Hessians; `off`
omits reasoning). The stream read timeout is 180 s
(`CHATGPT_READ_TIMEOUT_SECONDS`) because reasoning can be silent for a long
time; the page gives up after 240 s. If that model rejects reasoning, it is
removed once and stays disabled for that model during the run.

Credentials live in `%APPDATA%\NspireAI\chatgpt\` (or
`<NSPIREAI_HOME>\chatgpt\`). Each client/account pair has its own encrypted
record, with an active-record pointer. Windows DPAPI current-user encryption
protects the entire record, including long JWTs. The opaque host UUID is kept
in `host-id` and reused. Writes replace files atomically; sign-in, sign-out
and rotating refreshes share a process/file lock. Non-Windows storage is
plaintext with mode 0600 and a development-only warning. Do not copy Windows
credential files to another user or machine; sign in on that host separately.

To disconnect:

```bat
bridge\.venv\Scripts\python.exe scripts\chatgpt.py signout
```

This attempts remote refresh-token revocation, then clears local tokens even
when remote revocation cannot be confirmed (reported explicitly). Registration,
account label and host identity remain. Re-sign-in must validate the same
subject before replacing the selected registration's credentials.

Recovery messages:

| Error | Action |
| --- | --- |
| Not signed in / plan usage disabled | Run `signin` on the PC and allow plan usage. The next bridge question re-reads credentials without a restart. A valid identity alone does not grant inference. |
| State mismatch, cancelled consent, incomplete registration, code exchange failure, identity mismatch | Start sign-in again; rejected callbacks do not replace the existing account. An expired/used code is never reused. |
| HTTP 401 | One forced refresh is attempted. If admission is still rejected, sign in again on the PC. |
| Terminal refresh error (`invalid_grant`, `invalid_refresh_token`, `token_expired`, `refresh_token_expired`, `refresh_token_invalidated`, `refresh_token_reused`) | Tokens are cleared; sign in again. |
| `invalid_client` | Fix client configuration; repeated sign-in is not an automatic recovery. Credentials remain. |
| `subscription_sharing_user_not_eligible` | This ChatGPT account cannot use its plan here; no retry or OAuth loop. |
| `subscription_sharing_usage_limit_exceeded` | Manage usage in ChatGPT settings -> Usage; no retry or guessed reset time. |
| HTTP 403 region/policy restriction | Check account/region/policy and the PC diagnostics; no retry. |
| HTTP 503, `subscription_sharing_usage_unavailable`, `subscription_sharing_user_unavailable` | At most two retries after 2 and 5 seconds; credentials remain. |
| `subscription_sharing_unsupported_capability` | Reasoning is removed once if named; other named parameters are reported without retry. |
| `subscription_sharing_route_not_supported`, `subscription_sharing_invalid_user`, `chatpass_v2_scope_not_authorized`, `chatpass_v2_invalid_authorization_context` | Request/configuration rejection; no automatic retry or billing change. Inspect PC diagnostics. |
| Failed/incomplete/truncated stream or network error | No successful answer is saved. Retry later. Previously printed standalone deltas are provisional and may repeat on a bounded retry. |

Logs retain HTTP status, request id, and error bodies/codes/parameters.
Credential fields, JWTs, bearer strings and known secrets echoed in server
prose are redacted. Exceptions use short ASCII messages and suppress
underlying transport/JWT exception text. Callback URLs are never logged. The
CLI prints no tokens, authorization codes or PKCE verifiers.

Fake-only validation (no sign-in, OpenAI requests, browser, helper or calculator):

```bat
set NSPIREAI_HELLO_SETTLE=0
bridge\.venv\Scripts\python.exe -m unittest discover -s bridge -p "test_*.py"
```

Protocol references: [registration and sign-in](https://developers.openai.com/siwc/token-sharing-open-source/sign-in),
[accounts and sessions](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions),
[models and inference](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference),
[errors and recovery](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery).
