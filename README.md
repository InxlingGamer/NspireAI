# NspireAI

Chat with an LLM from a TI-Nspire CX II. Yes, really.

> Parts of this project were written with AI coding
>
> assistants. 

The calculator has a 320×240 screen, no network and about as much free RAM as
a 1998 flip phone, so it doesn't do any of the thinking. It's a terminal: you
type, it sends the keys over USB to a computer, and the computer talks to the
model, typesets the answer (Markdown, LaTeX, Chinese) into little grayscale
images and sends them back to be drawn. Everything that needs memory or
a brain lives on the host.

## What you get

- **Chat implementation** for ChatGPT plan usage, OpenAI API keys, or a built-in echo backend for host-side testing.
  A key on the calculator (Var) switches the thinking effort: off, low, high, max.
- **Answer rendering.** The host can render math, code and Chinese into image blocks; physical calculator receipt still requires the page-open round trip.
  as a wall of `\frac{...}`.
- **A real input line**: cursor, arrow keys, and a live preview of what you're
  typing. Math in plain input is picked up automatically.
- **Typing that doesn't hurt.** A QWERTY-by-position layout with an on-screen
  legend (Doc cycles through layouts), and Ctrl for LaTeX symbols.
- **Chinese input.** A pinyin IME with a candidate bar. Full sentences,
  abbreviations (`zg` → 中国) and half-typed syllables work, and it learns what
  you pick. Toggle with Ctrl+Space.
- **Web access.** The bridge can offer search and page-reading tools to the model, and can show what it looked up. Menu → 7 turns it off (or set `NSPIREAI_WEB=0`).
- **Persistent sessions** in the host bridge, stored in `%APPDATA%\NspireAI\sessions/`.
  Switch with the Cat key.
- **Quick commands** in a two-level menu. Edit `bridge/commands.default.json`
  or drop your own in `%APPDATA%\NspireAI\commands.json`.
- The bridge includes USB discovery and retry logic for a calculator connected through a port, hub or dock. Successful discovery is not proof that the page has an application channel.

## How it fits together

```text
calculator (Ndless program)  <--USB / NavNet service 0x5001-->  host helper (Java)
                                                                      |
                                                              Python bridge
                                            (LLM, renderer, IME, sessions, web tools)
```

Implementation details:

- The program in `src/page/page.c` runs from `main()` with interrupts back on
  and the OS UI task paced by hand, so USB keeps working while the stock
  OS browser is frozen.
- The calculator registers its own NavNet service. The host helper connects,
  speaks first and sends a keepalive every 250 ms.
- The page draws into its own double-buffered framebuffer, in the panel's
  odd portrait scan order.
- The wire format ("protocol 2", `bridge/protocol.py`) carries image blocks,
  overlay screens, key tables, previews, and also key injection and
  framebuffer dumps so tests can run without a human at the keyboard.
- While the page is open the calculator's file service is paused, so deploy
  only after closing it.

The implementation has been developed and exercised against a **CX II CAS running OS 6.2.0.333**. That device/version is the target test platform; it does not mean that the complete USB/NavNet or model round trip has passed. Other versions are untested. See [`docs/test-status.md`](docs/test-status.md) for the dated evidence.

## Running it

The commands below describe the intended development route. A successful build, upload, `READY`, or USB descriptor does not prove a working page-open transport. Check [`docs/test-status.md`](docs/test-status.md) before treating a physical run as complete.

This Windows fork needs Windows 10/11, TI-Nspire CX CAS Student Software
(licensed or trial; NspireAI uses its USB driver and Java runtime), and a CX II with stock
[Ndless](https://ndless.me) installed. The desktop release is `NspireAI.exe`;
see [README-FIRST](packaging/app/README-FIRST.txt) for installation and use.

For development, install `bridge/requirements.txt` in `bridge/.venv`, then use:

```bat
bridge\.venv\Scripts\python.exe scripts\chatgpt.py signin
scripts\win\run-bridge.cmd chatgpt
```

Close Student Software before starting the bridge, then open `nspire_ai` on
the calculator. Backends are `echo`, `openai`, and `chatgpt`. For OpenAI API
billing, set `OPENAI_API_KEY` and optionally `OPENAI_MODEL` / `OPENAI_BASE_URL`
in `%APPDATA%\NspireAI\env` and select `openai`.

The built-in system prompt asks for minimal, correct answers for a tiny screen.
`NSPIREAI_SYSTEM_PROMPT` replaces it; `none` or `off` disables it.
`NSPIREAI_EXTRA_PROMPT` appends extra instructions to either the default or
replacement prompt, unless prompts are disabled. Settings -> Extra instructions
for the model edits this value, including multiple lines. Restart the bridge
to apply changes to new questions.

See [Windows build instructions](docs/windows-build.md) for the page, osdump,
and host setup. The desktop package builder is `scripts/win/build-app.py`.

### Keys

| Key                          | What it does                                                                           |
| ---------------------------- | -------------------------------------------------------------------------------------- |
| enter / del / esc            | arm/send / erase / close the page (physical send path pending verification)            |
| ↑ ↓                        | scroll the chat                                                                        |
| ← →                        | move the cursor                                                                        |
| menu                         | quick commands (7 toggles web search)                                                  |
| cat                          | switch, create or delete chats                                                         |
| var                          | thinking effort                                                                        |
| doc                          | keyboard layout                                                                        |
| ctrl + space (or scratchpad) | Chinese input on/off                                                                   |
| letters, then 1–9 / space   | pick a candidate (space = first); arrows page; enter keeps the letters; esc drops them |
| ctrl + key                   | LaTeX symbols:`( )` → `{ }`, `÷` → `\`, `−` → `_`, `=` → `$` …  |

### If the calculator resets

Reinstall stock Ndless after a reset, then open `nspire_ai` again. Follow
[README-FIRST](packaging/app/README-FIRST.txt) for the recovery steps.

## Hacking on it

- Host tests: `bridge\.venv\Scripts\python.exe -m unittest discover -s bridge -p "test_*.py"`
- Desktop tests: `app-build\.venv\Scripts\python.exe -m unittest desktop.test_core`
- Inspect/control a live page: `scripts/pagectl.py` (`type`, `dump`, `status`).
- Standalone USB enumeration: `scripts/probe-nspire-usb.py --json`.

More detail lives in `docs/`:

- [`docs/test-status.md`](docs/test-status.md): what has actually been verified on real hardware, in order
- [`docs/navnet-transport.md`](docs/navnet-transport.md): the transport design
- [`docs/navnet-crash-investigation.md`](docs/navnet-crash-investigation.md): the freezes, and what fixed them
- [`docs/upstream-versions.md`](docs/upstream-versions.md): pinned upstream repos and licenses

## Safety and disclaimer

See [SECURITY.md](SECURITY.md) for supported versions and private vulnerability reporting.

Ndless is a jailbreak. The NspireAI page can freeze the calculator; use the
reset button on the back, then reinstall Ndless as described in
[README-FIRST](packaging/app/README-FIRST.txt). Never use NspireAI in exams or
where calculators are restricted. Press-to-Test disables Ndless. Do not update
the calculator OS past **6.4.0.74**.

NspireAI is provided without warranty; see GPL-3.0 sections 15-16 in
[LICENSE](LICENSE).

## Privacy

Questions, recent chat history, system/extra instructions and selected context
pack text are sent to the model service using your own account; optional web
tools send search queries to providers and fetch public sites. Chats, documents,
credentials and logs are also saved locally; see [Privacy](docs/PRIVACY.md) for
request details, logging, controls and deletion.
See [Sign in with ChatGPT](docs/chatgpt-sign-in.md) for plan usage, preview
limitations, credentials and sign-out.

## License and credits

NspireAI is free software under GPL-3.0; see [LICENSE](LICENSE) and
[NOTICE.md](NOTICE.md) for modification notices and third-party terms. Original
NspireAI by [TypeThe0ry](https://github.com/TypeThe0ry/NspireAI); calculator
jailbreak/runtime by [Ndless](https://github.com/ndless-nspire/Ndless).
