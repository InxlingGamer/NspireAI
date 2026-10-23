# Fork assessment and plan (2026-10-23)

Target: TI-Nspire CX II CAS, OS 6.4.0.74, stock Ndless r2022; host is a
Windows 11 laptop with TI-Nspire CX CAS Student Software installed.
Providers: ChatGPT Plus (priority), Claude Pro. Everything below separates
what was checked in this session from what upstream's own log claims.

## 1. Checked in this session

| Fact | Evidence |
| --- | --- |
| Ndless r2022 officially supports OS 6.4.0.74 on CX II CAS | Ndless README ("OS 6.2.0.333 + 6.4.0.74"); `ndless/src/resources/utils.c` maps the 6.4.0.74 CAS OS to index **49** (6.2.0.333 CAS is 46) |
| The user's Ndless files are the stock r2022 files NspireAI calls its verified baseline | `ndless_resources.tns` sha256 `5994e509…a41330` and installer sha256 `2370bc9e…3818c` match `var/ndless-r2022/verified/` byte for byte |
| A standard (non-persistent) Ndless install must be re-run after every reset or reboot | Ndless README; upstream `test-status.md` 2026-09-30 |
| Every OS function `src/page/page.c` calls exists in the 6.4.0.74 symbol map | `OS_cascx2-6.4.0.74.idc` from upstream Ndless: `TI_NN_Read/Write/Disconnect`, `TI_NN_SS_StartService/StopService`, `TCT_Local_Control_Interrupts`, `touchpad_read` all present |
| The page has exactly one hard-coded OS address and one OS-version gate | `TCC_TASK_SLEEP = 0x1042A1C4` (6.2.0.333) and `nl_osid() != 46`; every other absolute address is hardware MMIO (LCD 0xC0000010/0xC0000C1x, RTC 0x90090000, keypad 0x900E00xx, 0xDC0000xx) that does not depend on the OS |
| Neighbouring Nucleus functions moved by +0xC8 from 6.2 to 6.4 | `TCC_Create_Task` 0x1042A8C8→0x1042A990, `TCC_Terminate_Task` 0x1042A55C→0x1042A624; so `TCC_Task_Sleep` is *probably* 0x1042A28C on 6.4.0.74. **Unverified: must be confirmed before any build calls it** |
| The host transport uses TI's own NavNet library, which the Windows Student Software ships | `C:\Program Files\TI Education\TI-Nspire CX CAS Student Software\lib\navnet.jar`, `navnetcommproxy.jar`, `commproxy.jar`, `navnet.dll`, bundled OpenJDK 22.0.2, and TI USB drivers (`drivers\NspireCXII`) |
| So no WinUSB/Zadig driver swap is needed | The Java helper (`bridge/nspire-navnet-helper/`) talks through TI's driver; upload, screen capture and key injection also go through TI's Java API (`NspireRemoteControl.java`) |
| Upstream's host side is macOS-only | bash launchers, `/Applications/...app/Contents/Java` paths, `ioreg` USB probing, Unix control socket, `arch -arm64` |
| Upstream's AI backends are API-key only | `bridge/bridge.py`: echo, OpenAI (API key), DeepSeek/chat-completions (API key) |

## 2. Claimed by upstream's log (`docs/test-status.md`), not yet reproduced by us

All on a CX II CAS with **OS 6.2.0.333** and a **Mac** host:

- 2026-09-29: full page round trip (typed request → host → same-page response), stable screen, no freeze.
- Rendered math (matplotlib mathtext → grayscale image blocks, ≥35 KB/s), follow-up context, sessions, bridge restart with page open, input editing, all verified on the handheld.
- 2026-09-30: freezes in ~1/3 of page opens, fixed by delayed service registration + BYE/IDLE handshake (20/20 opens afterwards).
- **Unresolved:** 2026-10-01 the handheld died after ~2 h idle with the page open (~60,000 keepalive packets). Host-side mitigation (2 s idle keepalive) written but untested.
- The README's "physical send path pending verification" warnings predate the 09-29 entries (the log's newest entries are at the bottom; its top section is 09-28). Treated as stale, but nothing upstream claims counts until it passes on this calculator.

## 3. Architecture that upstream found works (keep it)

```text
calculator page (Ndless, runs in main(), IRQs on, paced by TCC_Task_Sleep)
   registers NavNet service 0x5001; session lives inside the service callback
        ⇅  USB, TI NavNet, 224-byte frames, fragments up to 64 KiB
Java helper using TI navnet.jar (host-as-client, host speaks first, keepalive)
        ⇅  stdin/stdout lines
Python bridge: sessions, rendering (Markdown + LaTeX → images), providers
```

Dead ends already documented upstream (do not repeat): resident tasks for
the page, parking the UI task while holding the host write lock, Lua page,
IRQ-scope build `ce92ae85…` (never upload), custom loader-boundary runtime,
calling OS functions missing from the symbol map (`TI_NN_GetConnMaxPktSize`
froze the handheld).

## 4. Reuse / modify / build

| Component | Verdict |
| --- | --- |
| `src/page/page.c` (calculator page) | **Reuse, port.** Resolve `TCC_Task_Sleep` per OS id (46 and 49) after on-device verification; UI additions limited by the ~60 KB loader budget (page is ~50 KB), so new screens come from the host as rendered overlays |
| Protocol 2 (`bridge/protocol.py`, page opcodes) | **Reuse.** Add opcodes only if needed (cancel, provider state) |
| Java NavNet helper | **Reuse, port** to Windows paths/JRE; verify the Windows `navnet.jar` API matches |
| Python bridge, `render.py`, `imagecodec.py`, `sessions.py`, `pagehost.py` | **Reuse.** Sessions move to `%APPDATA%`; renderer evaluated against deep-learning notation (matrices, `aligned`, `\mathbb`), possibly adding a fuller LaTeX path |
| bash scripts, `ioreg` probing, Unix socket | **Replace** with Python/Windows equivalents |
| Backends | **Build**: ChatGPT (Sign in with ChatGPT plan usage), Claude (official `claude` CLI headless), keep echo for tests |
| Companion app | **Build**: Windows tray app (status, provider, account, model, diagnostics, logs, reconnect) |
| N-Link / Rust `nspire-helper` (libusb) | **Drop on Windows** (would need WinUSB); TI Java API covers upload |
| Pinyin IME, web tools | Keep, off by default |
| Committed build junk (`target/`, `hs_err_*.log`, `.class`, `var/` screenshots, `.o/.elf/.tns`) | Remove in the fork, keep history |

## 5. Provider findings

**ChatGPT — Sign in with ChatGPT, "ChatGPT plan usage" (preview).**
OAuth 2 + PKCE with dynamic registration (`client_id=dynamic_agent_client`
on first sign-in, issued id saved), loopback redirect on `127.0.0.1`,
scopes `openid profile email offline_access resource.invoke
chatgpt.tokens.use.direct`, resource `https://api.openai.com/v1`. Inference
is the public Responses API (`/v1/responses`, `store:false`, `stream:true`,
history sent in `input`, guidance in `instructions`); models from
`/v1/models`. No coding agent involved. Open questions: the docs do not list
eligible plans, and a separate "Request a client ID" page says Sign in with
ChatGPT is offered to select commercial partners (that appears to cover the
website/plugin identity flows, not the open-source dynamic flow). Settled
only by a real sign-in with the user's Plus account. Fallback: Codex CLI
(installed, ChatGPT login) as a no-tools text backend.

**Claude — official Claude Code CLI, headless.** Anthropic's
legal-and-compliance page forbids third-party apps from offering Claude
login, routing requests through Free/Pro/Max credentials on behalf of their
users, or collecting/storing tokens; it explicitly does not prevent "an end
user from signing in to the unmodified Claude Code binary with their own
Claude subscription", and says plan limits assume "ordinary, individual
usage of Claude Code and the Agent SDK". Plan: the user installs Claude Code
on the laptop and signs in through Anthropic's own flow; the bridge runs
`claude -p` with all tools disabled, a replaced system prompt, no MCP/hooks,
in an empty working directory, streaming `stream-json`, never reading
credentials. `--bare` cannot be used (it ignores subscription login). This is
our reading of the published terms for a single person's own use, not a
legal opinion.

## 6. Phases

0. Requirements — done.
1. Research/feasibility — this document.
2. USB proof of concept on 6.4.0.74 + Windows: read-only probe confirms
   `TCC_Task_Sleep`; port Java helper; echo bridge; tests A–E on hardware.
3. Windows bridge + tray app, diagnostics, recovery, host tests.
4. Providers: ChatGPT plan usage (done 2026-10-23, verified standalone and on the calculator). Claude CLI: deferred by the user.
5. Calculator UI: provider/model switching, cancel, controls guide, math check.
6. Full integration on hardware.
7. QA: 2 h+ soak (upstream's open bug), unplug/replug, huge answers, odd input, provider outages.
8. Packaging (single installer/zip, no IDE), install + usage + recovery docs.
