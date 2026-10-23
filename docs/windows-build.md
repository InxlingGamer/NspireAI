# Building the calculator programs on Windows

Native MSYS2 build, no Docker or WSL. Verified 2026-10-23 on Windows 10 with
MSYS2 UCRT64, arm-none-eabi-gcc 16.2.0 and newlib 4.6.

## Prerequisites (once)

Install [MSYS2](https://www.msys2.org/) to `C:\msys64`, then in an MSYS2 shell:

```sh
pacman -S --needed mingw-w64-ucrt-x86_64-arm-none-eabi-toolchain \
  mingw-w64-ucrt-x86_64-boost mingw-w64-ucrt-x86_64-gcc make git patch
```

## Build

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
60,000. Check with `py -3 scripts/check-ngc-memory-budget.py src/page/nspire_ai.tns`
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
