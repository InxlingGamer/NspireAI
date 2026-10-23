# First-cut laptop package, 2026-10-23

Artifact: `dist/NspireAI-laptop-20261023-2c565f05.zip` (single top folder
`NspireAI-laptop/`). Built from SHA `2c565f0585bc1bbf8bee88b90c015ace0efc4d18`,
dirty working tree. No commit or branch change. The archive includes concurrent
ChatGPT backend changes present in the working tree; those were not authored
as part of this packaging task.

## Sources

Created `packaging/laptop/Setup.cmd`, `README-FIRST.txt` (three-line placeholder),
`setup.ps1`, `common.ps1`, `self-check.py`, `local-check.py`, `start.ps1`,
`stop.ps1`, `status.ps1`, and the three CMD shortcut wrappers. Created
`scripts/win/make-laptop-package.py` and this report.

The only bridge source change made for packaging is in `winhost.registry_installs`:
try both the registered InstallLocation and InstallLocation/DisplayName. This
PC's installer registers the parent `C:\Program Files\TI Education\`, which
would otherwise fail discovery at a non-default location. The default path
still takes precedence and an invalid explicit override still fails. No helper,
protocol, timing, or calculator sources were changed. Discovery already accepts
both CAS and non-CAS Student Software names; winhost's running-process exclusion
still names the CAS executable. The package scripts check both editions.

## Runtime selection and tree

The builder recursively walks AST Import/ImportFrom nodes from run_bridge.py,
pagectl.py, chatgpt.py, probe-nspire-usb.py, and bridge.bridge. It includes imports
inside functions and optional branches without executing any entrypoint.
The resulting Python manifest (also shipped as app/packaging/runtime-files.txt):

```text
bridge/__init__.py
bridge/bridge.py
bridge/chatgpt_auth.py
bridge/chatgpt_backend.py
bridge/commands.py
bridge/control.py
bridge/hostconfig.py
bridge/hostlock.py
bridge/imagecodec.py
bridge/ime.py
bridge/navnet_bridge.py
bridge/pagehost.py
bridge/protocol.py
bridge/render.py
bridge/sessions.py
bridge/transport.py
bridge/webtools.py
bridge/winhost.py
scripts/chatgpt.py
scripts/pagectl.py
scripts/probe-nspire-usb.py
scripts/win/run_bridge.py
```

Data-read audit: commands.default.json and requirements.txt are included.
Fonts come from Windows/matplotlib; the IME dictionary comes from jieba.
Home configuration, history, auth, caches and control files are runtime data
and are never copied from this PC. No extra repository font/sample data is
required by this path.

```text
NspireAI-laptop/
  Setup.cmd
  README-FIRST.txt
  VERSION.txt
  LICENSE
  app/
    bridge/                         Python files listed above + two data files
      nspire-navnet-helper/
        NspireNavnetHelper.java
        NspireRemoteControl.java
        build/
          NspireNavnetHelper.class
          NspireNavnetHelper$1.class
          NspireNavnetHelper$2.class
          NspireRemoteControl.class
    scripts/                        Python files listed above
      win/run-bridge.cmd
    packaging/
      setup.ps1, common.ps1, self-check.py, local-check.py
      start.ps1, stop.ps1, status.ps1
      Start NspireAI.cmd, Stop NspireAI.cmd, NspireAI Status.cmd
      runtime-files.txt
  calculator/
    nspire_ai.tns
    nspire_ai.tns.sha256
    ndless/
      ndless.cfg.tns
      ndless_installer_4.5.5-6.2.0-6.4.0.tns
      ndless_resources.tns
      README.md
```

All ZIP file entries have the same timestamp, so extracted classes are not
older than sources. No tests, .venv, __pycache__, credentials or dev TNS are
included. `git check-ignore dist/probe` succeeds.

Final archive audit output:

```text
ZIP AUDIT PASS: 52 files; single top folder; no venv/tests/dev TNS.
ZIP AUDIT PASS: helper class timestamps >= Java source timestamps.
ZIP AUDIT PASS: all runtime/data/wrapper bytes match the tested extraction.
```

## Verification and limits

No USB/probe/helper/bridge launcher was executed. No actual bridge was stopped
or signaled. All test commands used explicit temporary NSPIREAI_HOME directories;
the real APPDATA home was not accessed. No sign-in, inference, models, winget,
registry writes, Python installation or real desktop shortcut writes occurred.

Normal setup executes bundled Java `-version`. The hard prohibition on running
TI Java here takes precedence: all setup tests used the extra test-only
`-SkipJavaVersionCheck` switch. Build metadata reads jre/release instead of
executing Java: TI DisplayVersion 6.3.0.119, bundled Java 22.0.2.

Build command: `py -3 scripts/win/make-laptop-package.py`. Trimmed actual output:

```text
PASS: ...\src\page\nspire_ai.tns: Zehn header well formed
Prebuilt helper classes are current.
Page SHA256: 9cf588316772663aeef8f4741559a7cf98f642cc0c81a461c46f73840ff7b7f9
ZIP: ...\dist\NspireAI-laptop-20261023-2c565f05.zip
```

Clean setup was attempted in an extracted folder with spaces using Python 3.12,
`-SkipPythonInstall -SkipSignIn -SkipJavaVersionCheck -DesktopDir <temporary desktop>`.
It did **not** complete: the sandbox denies writes inside Python-created
temporary directories during ensurepip, including after redirecting TEMP/TMP
inside the workspace. Actual diagnostic:

```text
[OK] Creating the Python environment in app\bridge\.venv.
Error: Command '[...\Scripts\python.exe, -m, ensurepip, --upgrade, --default-pip]' returned non-zero exit status 1.
PermissionError: [Errno 13] Permission denied: '...\tmpgd1ed7fk\pip-25.0.1-py3-none-any.whl'
```

Fallback verification copied already-installed site-packages from the existing
repository venv into the temporary venv and seeded its requirements hash. This
does **not** verify dependency download/installation or a clean laptop setup.
With that explicitly preseeded environment, the final ZIP was extracted into
another folder with spaces and setup succeeded twice; repeat took 7.70 seconds.
The real render self-check counts successful calls through _mathtext_box,
preventing the renderer's plain-text fallback from masquerading as math success.
Actual output included:

```text
No broken requirements found.
[OK] Requirements unchanged; installed dependencies are consistent.
[OK] Imports and LaTeX render passed (real mathtext, temporary PNG).
[OK] Prebuilt Java helper classes are present.
[!!] ChatGPT: not signed in (sign-in skipped). Run Setup again without -SkipSignIn before chatting.
[OK] Shortcut: NspireAI Start
[OK] Shortcut: NspireAI Stop
[OK] Shortcut: NspireAI Status
```

Status/stop with an empty isolated home and Start with **only** -DryRun:

```text
ChatGPT: not signed in -> run Setup again
Bridge: not running
Calculator page: not running (no bridge)
Helper restarts: 0
Bridge is not running.
PYTHONUNBUFFERED=1 NSPIREAI_NO_TAKEOVER=1 NSPIREAI_FORCE_TAKEOVER=0
cmd.exe /d /s /c ""<app>\scripts\win\run-bridge.cmd" chatgpt >> "<home>\bridge.log" 2>&1"
```

The actual argument string used the full extracted paths with spaces. The same
Get-LaunchArguments function launched a harmless CMD stand-in hidden through
Start-Process, then the calling PowerShell exited without waiting. A separate
command read the final log, proving append, both streams, arguments and survival
after the parent exited:

```text
existing log preserved
STANDIN stdout args=chatgpt
STANDIN stderr
STANDIN finished after parent exit
```

Registry-only discovery with the default ProgramFiles path masked returned the
real TI installation using the new parent-directory fallback. All five PS1
files parse under Windows PowerShell 5.1. `git diff --check` passes (an unrelated
concurrent docs/test-status.md CRLF warning is emitted).

Host suite command, started at 11:26 local with a fresh isolated home:

```text
NSPIREAI_HELLO_SETTLE=0
bridge\.venv\Scripts\python.exe -m unittest discover -s bridge -p "test_*.py"
```

At 11:39 local it was still active (test Python PID 30400, tool session 28969),
with no summary returned. Output is directed to `var/laptop-host-tests.txt`.
This is **not a passing host-suite result**, and its cause has not been
established. No Python/Java process was stopped, killed or signaled.

Cleanup: the three empty build homes were removed. Recursive cleanup of the
extraction tree and ACL reset were rejected by sandbox policy (`blocked by
policy`). The temporary tree remains at
`var/laptop verification 4ed897990cc544658ef95e240344adb3/`, including the active
test's isolated home and preseeded verification venv. ensurepip also left
inaccessible temporary directories (one observed path was
`%LOCALAPPDATA%\Temp\tmpgd1ed7fk`). None of these is the real NspireAI home.

## Real laptop risks

- Clean venv and pip installation need an unrestricted rerun. Python 3.12 is
  preferred; 3.11/3.13 are accepted only after dependency installation and checks.
- Bundled Java execution/version validation, browser consent, successful plan
  usage, USB startup, graceful live stop, recovery and a calculator chat remain
  untested here. A different TI version warns; Java below 22 blocks setup.
- Desktop resolution uses Environment.GetFolderPath('Desktop'), including a
  OneDrive redirect; that actual OneDrive setup has not been tested.
- Defender/SmartScreen, downloaded ZIP policy, execution policy enforcement,
  firewall restrictions, proxy/TLS configuration and VPN effects need laptop
  validation. Do not toggle VPN during a calculator session.
- Keep the extracted folder in its final location; moving it breaks shortcuts.
  Setup again recreates them. The calculator TNS/Ndless files are shipped only;
  setup does not transfer them or install Ndless.
- Control starts after USB detection. Before that, Status reports no bridge and
  Stop cannot stop the waiting launcher through pagectl. A responsive control
  endpoint means the host is running, not that a calculator chat was tested.

## Shortcut readback (actual output from final extracted package)

```text
TargetPath: C:\Users\<you>\Desktop\Claude Projects\Nspire AI Chat\NspireAI\var\laptop verification 4ed897990cc544658ef95e240344adb3\final zip extraction\NspireAI-laptop\app\packaging\Start NspireAI.cmd; Arguments: ; WorkingDirectory: C:\Users\<you>\Desktop\Claude Projects\Nspire AI Chat\NspireAI\var\laptop verification 4ed897990cc544658ef95e240344adb3\final zip extraction\NspireAI-laptop\app
TargetPath: C:\Users\<you>\Desktop\Claude Projects\Nspire AI Chat\NspireAI\var\laptop verification 4ed897990cc544658ef95e240344adb3\final zip extraction\NspireAI-laptop\app\packaging\Stop NspireAI.cmd; Arguments: ; WorkingDirectory: C:\Users\<you>\Desktop\Claude Projects\Nspire AI Chat\NspireAI\var\laptop verification 4ed897990cc544658ef95e240344adb3\final zip extraction\NspireAI-laptop\app
TargetPath: C:\Users\<you>\Desktop\Claude Projects\Nspire AI Chat\NspireAI\var\laptop verification 4ed897990cc544658ef95e240344adb3\final zip extraction\NspireAI-laptop\app\packaging\NspireAI Status.cmd; Arguments: ; WorkingDirectory: C:\Users\<you>\Desktop\Claude Projects\Nspire AI Chat\NspireAI\var\laptop verification 4ed897990cc544658ef95e240344adb3\final zip extraction\NspireAI-laptop\app
```

## Reviewer rerun outside the sandbox (Claude, 2026-10-23 11:42)

Zip rebuilt from the working tree, extracted to a scratch folder with spaces,
`setup.ps1 -SkipPythonInstall -SkipSignIn -DesktopDir <temp>` with a temp
`NSPIREAI_HOME`: **clean install passed in 55 s** (new venv from Python
3.12.10, pip upgrade, all requirements, `pip check` clean, bundled Java check
ran (`java -version`, 22), import + real mathtext render, three .lnk files).
`status.ps1 -NoPrompt` against the real home read "signed in (plan usage on) /
Bridge: running / page open"; against the temp home "not signed in / not
running"; `stop.ps1` (temp home) "Bridge is not running."; `start.ps1 -DryRun`
quoting correct. Not run: `start.ps1` for real, sign-in, laptop.
