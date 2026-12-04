# Windows fork design notes

The target calculator is a TI-Nspire CX II CAS running OS 6.4.0.74 with stock
Ndless r2022. The target host (Windows 11) has TI-Nspire CX CAS Student Software
installed for its USB driver, Java runtime, and NavNet libraries. Windows 10
is also covered by host development notes in the [Windows build notes](windows-build.md).

## Architecture

The calculator page (`src/page/page.c`) is a thin terminal. It edits input and
shows image blocks; the host owns models, rendering, sessions, context packs,
menus, word suggestions, and web tools. The page registers NavNet service
`0x5001`. The Java helper and Python bridge exchange framed messages through
stdin/stdout; NavNet carries them over USB.

The Windows app starts `scripts/win/run_bridge.py` through `desktop/runner.py`.
The launcher checks exclusive ownership and Student Software state before
opening the Java helper. `bridge/winhost.py` locates TI's installation and
manages helper/server processes. No replacement USB driver is required.

The app uses the authenticated loopback control endpoint for status and stop.
Stop is refused while the page is open or silent. The app can cancel a start
that is still waiting for USB, before the bridge opens the helper.

## Calculator constraints

Only stock Ndless is supported. OS-specific function addresses must be
verified for the exact OS version. In particular, `TCC_Task_Sleep` is not named
in Ndless's symbol maps; the osdump probe and offline analyzer provide evidence
for its location. Never infer a callable address from a neighbouring version.

Ndless's maps identify OS 6.2.0.333 CAS as ID 46 and 6.4.0.74 CAS as ID 49.
The page supports these IDs and rejects unsupported OS versions. Keep page
builds within the 60,000-byte loader budget; host-rendered screens avoid
expanding the calculator image unnecessarily.

Frames carry at most 224 payload bytes. Larger messages are fragmented; the
page's receive buffer is 96 KiB and the Python reassembler defaults to 64 KiB.
A USB descriptor or host `READY` state alone does not prove an application
connection or a same-page question/answer round trip.

## Backends and storage

Supported backends are `echo`, `openai` (API key), and `chatgpt` (Sign in with
ChatGPT plan usage). Account eligibility and available models are determined
by the provider. Plus was verified during the Windows fork's development;
that observation does not establish eligibility for every plan.

The OpenAI API backend retains its existing Responses API path. The separate
OpenAI-compatible chat-completions implementation remains available in the
bridge module. ChatGPT plan usage sends system messages as `instructions`,
conversation messages as `input`, and sets `store:false` on the request.

Runtime data defaults to `%APPDATA%\NspireAI`; `NSPIREAI_HOME` overrides it.
The env file is parsed as data, never executed. Windows credentials use
current-user DPAPI encryption. The desktop release bundles Python and Qt, so
normal users do not install Python separately.

## Evidence and further validation

[Test status](test-status.md) and the [NavNet crash investigation](navnet-crash-investigation.md) retain dated
hardware observations, including upstream macOS experiments. They are historical
evidence rather than instructions to recreate those experiments. The removed
upstream code remains in Git history.

Offline unit tests verify host behavior with fake backends and helpers.
Hardware reconnect, extended idle, page closure, real sign-in, and release
installation require separate validation on the target host and calculator.
