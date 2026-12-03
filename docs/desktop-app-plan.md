# Plan: NspireAI desktop app (`NspireAI.exe`)

Courses were renamed Context packs on 2026-12-03.

Written 2026-12-01 at the end of the context packs chat.
Status: **2.0 released and installed on this PC; laptop pending** (see HANDOFF.md §0). Read HANDOFF.md §0 and §6 first.

## 1. Goal (user's words, 2026-12-01)

"I want the Nspire AI program to actually be a .exe file with a UI that is
modern, intuitive, and clean that will replace the three script files.
Everything should work the EXACT same functionally on the calculator. It
should look like it is not vibe coded but still look clean, modern,
professional, and the .exe should have an icon."

So:
- One Windows program, `NspireAI.exe`, with its own icon, replaces the
  desktop shortcuts **NspireAI Start**, **NspireAI Stop** and **NspireAI
  Status** (`packaging/laptop/start.ps1`, `stop.ps1`, `status.ps1`,
  `common.ps1`, `local-check.py`).
- **The calculator side does not change.** No page rebuild, no upload, no
  protocol change. The bridge (`bridge/*.py`, the Java helper, the env file,
  `%APPDATA%\NspireAI\*`) runs exactly as `run-bridge.cmd chatgpt` runs it
  today. The app is a new front end on top of the same bridge.
- Look: a real Windows 11 app (Fluent), calm and precise. Not a web page in a
  window, not a dashboard of glowing cards.

## 2. What the scripts do today (must be kept, behaviour for behaviour)

**Start** (`start.ps1`):
- Already running (control endpoint answers `status` with `ok`) -> say so, do
  nothing.
- Refuse while TI-Nspire Student Software (either edition) runs: "Close
  TI-Nspire Student Software first".
- Create `%APPDATA%\NspireAI` (or `NSPIREAI_HOME`); rotate `bridge.log` to
  `bridge.log.old` when over 20 MB; append the marker line
  `=== bridge start <yyyy-MM-dd HH:mm:ss> (shortcut) ===`.
- Launch `scripts\win\run-bridge.cmd chatgpt` hidden, output appended to
  `bridge.log`, working directory `app`, with `PYTHONUNBUFFERED=1`,
  `NSPIREAI_NO_TAKEOVER=1`, `NSPIREAI_FORCE_TAKEOVER=0`.
- Wait up to 60 s: control endpoint up -> "Bridge running. Open nspire_ai on
  the calculator."; launcher exited -> show the last 15 log lines, fail; the
  log shows `waiting for a TI-Nspire CX II on USB` after this run's marker ->
  "Waiting for the calculator: plug it in (USB)".

**Stop** (`stop.ps1`):
- Not running -> say so.
- Find the bridge process from the port in `bridge.port` (the listening
  socket's owner), hold its handle, send the control `stop`. If the bridge
  refuses (page `open` or `silent`) -> "The calculator page may still be
  open. Press Esc on the calculator to close NspireAI, then run Stop again."
- Wait up to 30 s for that process to exit. **Never kill it.**

**Status** (`status.ps1`): ChatGPT signed in + plan usage (from
`scripts\chatgpt.py status`); bridge running or not; page state
(`none` = not opened since the bridge started, `open`, `closed`, `silent` =
not heard from recently, may be closing or unplugged); helper restarts; log
path; L opens the log in Notepad.

**Setup** (`setup.ps1`, kept or folded in: decision D3): unblock files, find
TI Student Software + its Java >= 22, Python 3.12 (winget offer), venv +
requirements, import/mathtext self-check, helper classes present,
`chatgpt.py signin` if needed, desktop shortcuts.

Safety rules that the app must keep (HANDOFF §6): never stop the bridge or
anything else while the page may be open (`silent` is NOT closed); one bridge
at a time (`bridge.lock`); never kill the bridge process; Student Software
must be closed.

## 3. Recommended technology (confirm with the user: decision D1)

**Python + PySide6 (Qt 6.8+, Qt Quick/QML with the `FluentWinUI3` style),
frozen with PyInstaller (one-folder build) into `NspireAI.exe`.**

Why:
- Same language as the bridge: the app can freeze the bridge, its
  dependencies (matplotlib, PyMuPDF, httpx, ...) and the compiled Java helper
  classes into one folder. **The laptop then needs no Python install, no venv
  and no pip**: extract, run `NspireAI.exe`. (TI Student Software is still
  needed for its USB driver, NavNet jars and Java.)
- The bridge keeps its exact code path: the app starts **itself** as the
  bridge, `NspireAI.exe --bridge chatgpt` (a hidden child process that runs
  `scripts/win/run_bridge.py`'s `main(["chatgpt"])`), with the same
  environment variables and log redirection as `start.ps1`. The UI talks to
  it only through the existing control endpoint (`bridge.port` +
  `bridge.token`, commands `status` and `stop`), like the scripts do.
  Closing the window does not stop the bridge (tray icon keeps running).
- Qt's FluentWinUI3 style gives native Windows 11 controls (and a sane
  Windows 10 look on this PC), light/dark from the system.

Alternatives considered:
- C# WinUI 3 / WPF (.NET 9 Fluent theme): most native look, small exe, but
  needs a new .NET SDK on this PC (only 5.0.408 is installed) and still
  needs Python + venv on the laptop for the bridge, so Setup stays. Pick this
  only if the user prefers it.
- Electron/Tauri: heavy, looks like a web page. No.

Not installed yet on this PC: PySide6, PyInstaller (pip, into a separate
build venv `app-build\.venv` so `bridge\.venv` stays as it is). Ask the user
before installing.

## 4. The app

### Windows and flow
- **Single main window** (~880 x 600, resizable, min ~720 x 520), left
  navigation rail with 4 pages: **Home**, **Context**, **Settings**, **Log**.
  Mica backdrop on Windows 11 (plain on Windows 10). Title bar shows the
  icon and "NspireAI".
- **Tray icon** (same icon; small colored state dot is optional): left click
  opens the window; menu: Open, Start/Stop bridge, Open log, Quit. Closing
  the window hides it to the tray while the bridge runs (one-time hint).
  Quit = Stop rules (refuses while the page is open) and then exit; if the
  bridge is not running, exit at once.
- **Single instance**: a second `NspireAI.exe` brings the first window
  forward (named mutex / local socket).
- Optional (D4): start with Windows (Startup shortcut or Run key), start the
  bridge automatically when the app opens.

### Home
- One status panel with three rows, each with a Fluent icon, a label and a
  plain-language value:
  - **Bridge**: Stopped / Starting... / Waiting for the calculator (plug in
    USB) / Running.
  - **Calculator**: Not connected / Connected, NspireAI closed / NspireAI open /
    Not heard from (may be closing or unplugged). (From `page_state`,
    `helper_state` and the USB wait line.)
  - **ChatGPT**: Signed in as <email> (plan usage on) / Not signed in, with
    a **Sign in** button (runs the existing `chatgpt.py signin` flow: browser
    opens; the app shows "Waiting for sign-in in your browser...").
- One primary button: **Start** / **Stop** (disabled with the reason shown
  while the page is open: "Press Esc on the calculator to close NspireAI
  first"). Secondary: "Open log".
- Short next-step line under the panel, e.g. "Open nspire_ai on the
  calculator." Model in use (`gpt-6.2-sol`) and reasoning (high) shown small.
- Poll the control endpoint every 1-2 s while the window is visible (no
  polling faster than the scripts' own checks; the bridge is not changed).

### Context
- List of packs from `bridge/contextpacks.py` (`ContextPacks.list()`): name,
  files, ~tokens, "cut" badge when over the limit. Empty state explains:
  "A context pack is a folder of your files (PDF, text, Markdown). Its text is sent with every question in a chat started with it on the calculator (cat, then c)."
- Buttons: **Add context pack...** (asks for a name, creates the folder, file picker
  for PDFs/txt/md, copies them), **Open context packs folder** (Explorer at
  `%APPDATA%\NspireAI\context`), per-pack **Open folder** and **Remove**
  (moves the folder to the Recycle Bin after a confirm). Refresh on focus.
- Same note as the calculator: each question in a context pack chat sends the
  pack text (text only; figures and images are not sent).

### Settings (each maps to an existing setting; nothing new in the bridge)
- Model: from `/v1/models` (`chatgpt.py models`), stored as `CHATGPT_MODEL`
  in the bridge env file (`bridge.bridge.env_file_path()`), default = first
  listed.
- Default reasoning: off / low / high (`CHATGPT_REASONING`, default high).
- Web search on/off (`settings.json` key `web`, same file the calculator's
  menu 7 writes).
- Keep the PC awake while the calculator is open (`NSPIREAI_KEEP_AWAKE`:
  display / system / off).
- ChatGPT account: email, Sign out (`chatgpt.py signout`).
- Changes that the bridge reads only at start say "applies after the bridge
  restarts".
- About: version (git sha, build date), page sha256 the package expects,
  links to the log and data folders.

### Log
- Tail of `bridge.log` (last ~500 lines, follows new lines), monospace,
  filter box, "Only problems" toggle (SEVERE / Traceback / ERR / DISCONNECTED),
  **Open in Notepad**, **Copy diagnostics** (status JSON + versions + last
  200 log lines, no tokens: never copy `chatgpt/` files or the env file).

## 5. Design rules ("not vibe coded")

- Windows 11 Fluent: Segoe UI Variable, type ramp 12/14/20/28, 4 px grid,
  8 px corner radius on surfaces, 4 px on controls, system light/dark.
- One accent color, taken from the icon (teal, see §6); everything else
  neutral. State colors only for state (green running, amber waiting, red
  error), always with a text label too.
- Icons: Segoe Fluent Icons (system font), one size (16 px) in rows.
- No gradients, glows, glassy cards, emoji, "AI sparkles", marketing copy,
  card-inside-card, or centered hero text. Left-aligned content, generous
  but consistent spacing.
- Copy: short, sentence case, plain verbs ("Start", "Stop", "Open log"),
  errors say what to do next. Same words as the calculator ("context pack",
  "chat").
- Keyboard: Tab order, Enter on the primary button, Ctrl+L log; accessible
  names on every control; text contrast >= 4.5:1 in both themes.
- Check every page in light and dark, at 100% and 150% scaling, on Windows 10
  (this PC) and Windows 11 (laptop) with screenshots before calling it done.
- Review with the `impeccable` / `design:design-critique` skills on the
  screenshots and fix what they find.

## 6. Icon (generate with Codex: `codex-imagegen` skill)

Brief for Codex (Claude's design, the user asked Claude to specify it):

> App icon for "NspireAI", a Windows desktop app that connects a graphing
> calculator to an AI chat over USB. Square 1024 x 1024 master, Windows 11
> Fluent app-icon style: a single rounded-square tile filling the canvas
> with about 8% transparent margin, corner radius about 22% of the tile.
> Tile color: deep teal #0E6E73, flat, with at most a very subtle top-to-
> bottom lightening (no shine, no glow). On the tile, centered and about 62%
> of the tile's height: a simple front-view handheld graphing calculator
> silhouette in off-white #F5F7F7, slightly taller than wide, rounded
> corners. Its upper third is a screen inset in dark teal #0A3F43 containing
> one small rounded speech bubble in the teal accent #2BC4B6 with three
> evenly spaced off-white dots. Below the screen, a 4 x 3 grid of small
> rounded-rectangle keys in a light gray-teal #C9D6D6. Clean vector look,
> crisp edges, consistent stroke-free geometry, one soft shadow under the
> calculator at most. No text, no letters, no logos (no TI or Texas
> Instruments marks), no robots, no sparkles, no circuitry, no 3D
> perspective. It must stay recognizable at 16 x 16 pixels: big shapes,
> strong contrast between tile, calculator body and screen.

Then (Claude): check it at 16/24/32/48 px; if the keys turn to mush at
16-24 px, make a simplified small variant (body + screen + bubble only).
Build `NspireAI.ico` with Pillow (16, 20, 24, 32, 40, 48, 64, 96, 256),
use it for the exe, the window, the tray, and the shortcuts. Save the master
PNG and the .ico in `packaging/app/icon/`. Show the user the icon at
large and small sizes before building with it.

## 7. Build and packaging

- New `app/` package in the repo (e.g. `desktop/` with `main.py`, QML files,
  `backend.py` for status/start/stop/log, tests) + `scripts/win/build-app.py`
  (PyInstaller spec: one-folder, windowed, icon, Windows version resource
  with product name, version, git sha; includes `bridge/` data files, the
  compiled helper classes, `en_words.txt.gz`, fonts used by render).
- Output: `dist/NspireAI-<date>-<sha>/NspireAI.exe` + `_internal/`, zipped for
  the laptop together with `calculator/` (page + Ndless files) and a short
  README-FIRST.txt (extract, run NspireAI.exe, sign in, context packs).
- Unsigned exe: Windows SmartScreen will say "Windows protected your PC" the
  first time (More info -> Run anyway). Say so in the README. Check that
  Windows Defender does not flag the PyInstaller build (scan the folder).
- `make-laptop-package.py` either builds this new layout or stays for the
  old one until the app is accepted (D3).

### Version numbers (user, 2026-12-01)

"For the NspireAI-laptop zip it should have actual versions like 1.2, 1.3
etc. in the zip file, not all of these random characters."
- One version file at the repo root, `VERSION` (plain `MAJOR.MINOR`, e.g.
  `1.2`), the only place the number is set. Bump it by hand (or with
  `build-app.py --bump`) for every package that leaves this PC.
- Zip name: `NspireAI-laptop-1.2.zip` (later `NspireAI-1.3.zip` for the app
  package: D5). No date or sha in the file name.
- The git sha, dirty flag and build date stay inside `VERSION.txt` in the
  package and in the app's About page, for debugging only.
- The exe's Windows version resource (Properties -> Details), the window's
  About page and the tray tooltip show the same number.
- The build refuses to overwrite an existing zip with the same version, and
  refuses a dirty tree (as today).
- Local git tag `v1.2` on the commit a package was built from (local only;
  pushing needs the user's OK).
- Numbering so far (proposal, confirm in D5): October laptop package = 1.0,
  word suggestions (413395b7) = 1.1, context packs (4b5fd085, on this PC now)
  = 1.2. Do this first: switch `make-laptop-package.py` to the new name and
  rebuild 1.2 from `4b5fd08` so the user's laptop gets `NspireAI-laptop-1.2.zip`.

## 8. Steps (in order)

0. Versioned zip names (above): `VERSION` = 1.2, `make-laptop-package.py`
   names the zip from it, tag `v1.2` locally, rebuild, give the user
   `NspireAI-laptop-1.2.zip` (same contents as the 4b5fd085 zip).
1. Settle decisions D1-D5 with the user (one AskUserQuestion).
2. Generate the icon (Codex, §6), show it, fix small sizes, make the .ico.
3. Build venv for the app (`app-build\.venv`: PySide6, PyInstaller + the
   bridge requirements). Ask before installing.
4. App core without UI: `AppBackend` = status (control endpoint, chatgpt
   status, USB wait detection), start (exact §2 behaviour), stop (exact §2
   behaviour, never kill), log tail, context packs, settings read/write. Unit
   tests with a fake control server and temp homes (port the scripts'
   behaviour into tests first, then code).
5. `--bridge` mode in the same exe: runs `run_bridge.main(["chatgpt"])`
   with output to `bridge.log`; check `bridge.lock`, takeover rules and env
   flags are identical to the script launch.
6. UI (QML, FluentWinUI3): Home, Context, Settings, Log, tray, single
   instance. Codex implements from a precise brief; Claude reviews every
   diff and drives it with screenshots (light/dark, 100/150%).
7. Freeze with PyInstaller; run the frozen app on this PC from a folder
   outside the repo; Defender scan; startup time; size.
8. Hardware regression on this PC (user's OK; reset steps first; no upload
   needed): Start from the app, open nspire_ai, normal question, context pack chat
   (cat -> c -> 1), word suggestions, menu 7 web toggle, Stop refused while
   the page is open, Esc then Stop works, cable pull and replug recovery,
   app closed to tray with the page open, Quit refused while open. Compare
   with the script launch: same log lines, same `pagectl status`.
9. Replace on this PC: user's OK, then install the zip in a new folder,
   remove the old shortcuts (or keep Setup for the fallback), pin the app.
10. Commit (user's OK), update HANDOFF, then walk the user through the laptop
    (new folder, run NspireAI.exe, SmartScreen, sign in, context packs).

## 9. Decisions for the user (ask once, at the start)

- **D1 Technology:** PySide6/QML frozen (recommended: no Python on the laptop)
  vs C# WinUI 3/WPF (needs Python + Setup kept).
- **D2 Bridge lifetime:** closing the window keeps the bridge running in the
  tray (recommended) vs closing = stop.
- **D3 Setup:** fold Setup into the app's first run (recommended with D1 =
  PySide6) vs keep Setup.cmd.
- **D4 Start with Windows / auto-start the bridge when the app opens:** off
  by default (recommended), as toggles in Settings.
- **D5 Version numbers:** confirm 1.0 / 1.1 / 1.2 for the past packages, and
  whether the first desktop-app release is 1.3 or 2.0 (recommended 2.0: the
  install changes from Setup + shortcuts to one exe).

## 10. Done means

- `NspireAI.exe` with the icon starts, stops and shows status exactly as the
  scripts did (same log lines, same refusals), plus Context, Settings, Log.
- All host tests pass (510 today) plus the app's own tests.
- Hardware regression list (§8 step 8) passed on this PC with screenshots;
  calculator behaviour unchanged (page `574a0a9f…` still on the handheld).
- Laptop package rebuilt; the user has installed it on the laptop.

## 11. Decisions (user, 2026-12-01, "NspireAI desktop app" chat)

- **D1 + D3:** PySide6/QML frozen with PyInstaller; **no Setup.cmd**: the
  first run of the app checks TI Student Software and signs in to ChatGPT.
- **D2:** closing the window keeps the bridge running in the tray.
- **D4:** "Start the bridge when NspireAI opens" toggle in Settings (off by
  default). **No** start-with-Windows option.
- **D5:** past packages 1.0 (October), 1.1 (word suggestions), 1.2 (context
  packs, `NspireAI-laptop-1.2.zip`, tag `v1.2` on ece80d3). First app
  release = **2.0** (`NspireAI-2.0.zip`).
- Laptop: still has the October package (1.0) as of this answer.
