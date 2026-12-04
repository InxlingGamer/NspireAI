# Desktop app design record

The 2.0 desktop app replaced the Windows Start, Stop and Status shortcuts in
December 2026. This is the design record. See the [build guide](../BUILDING.md)
for current instructions and the [verification record](test-status.md) for
dated test results.

## Design decisions

- Use PySide6 and Qt Quick/QML with FluentWinUI3. PyInstaller freezes a
  one-folder build with the bridge, Qt, Python, fonts and Java helper classes.
  The user still installs TI Student Software for its USB stack and Java.
- The desktop app starts a hidden bridge child and talks to its authenticated
  loopback control endpoint. The calculator page and USB framing stay the
  same for the 2.0 move from scripts to the app.
- One desktop instance owns the window and tray icon. Closing the window
  keeps a running bridge in the tray. Starting the bridge when the app opens
  is optional and off by default. The app does not start with Windows.
- The ZIP replaces the old setup script. The version is read from `VERSION`
  and appears in the ZIP name, About panel and Windows version resource.
  Build metadata records the Git revision, dirty flag and build date.
- Use an app icon that remains readable at 16, 24, 32 and 48 pixels.
  Source files are in [the packaging icon directory](../../packaging/app/icon/).

## Compatibility with the script launcher

- **Start** checks existing bridge ownership and refuses while Student
  Software owns the USB device. It rotates the 20 MB log, starts a hidden
  bridge with takeover disabled, and reports whether the bridge is waiting
  for USB, ready, or failed.
- **Stop** uses the authenticated control endpoint and waits for the owned
  bridge process. Open and silent page states prevent a normal stop. The app
  must keep this protection on both Home and the tray.
- **Status** shows bridge and page state, ChatGPT sign-in, and helper
  reconnects. The calculator page must send BYE for a confirmed close.
- Keep sessions, account data, logs and context packs in the same local data
  folder as the script launcher. The app does not copy them into the ZIP.

## User interface

- **Home** shows the bridge and calculator state and the main Start or Stop
  action.
- **Context** adds, opens and manages local reference packs and shows the
  amount of text that may be sent.
- **Settings** covers sign-in, model, reasoning, web search, extra instructions,
  keep-awake and auto-start. About shows build and license information.
- **Log** shows recent bridge messages and offers a diagnostic copy action.
- Use readable light and dark themes, keyboard focus, and status text that
  does not depend on color. Check normal and scaled desktop layouts.

## Verification plan

- Run fake-host tests for start, stop, status, settings and page-state guards.
- Check frozen startup from a folder with spaces, both themes and the tray.
- On hardware, exercise a regular chat, a context-pack chat, word suggestions,
  Menu 7, cable removal and reconnect, window close to tray, Stop and Quit
  refusal while the page is open, then Esc and a clean Stop.
- Verify the Windows package from a clean extraction and check that the app
  preserves existing local data. Follow the [hardware safety rules](../../CONTRIBUTING.md#hardware-safety).
