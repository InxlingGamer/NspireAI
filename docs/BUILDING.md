# Build NspireAI on Windows

Use Windows x64, Git, MSYS2 with UCRT64, a JDK 22 or newer, and 64-bit CPython 3.12. Run the Windows commands below in Command Prompt from the repository root.

## Set up Python

```bat
py -3.12 -m venv bridge\.venv
bridge\.venv\Scripts\python.exe -m pip install -r bridge\requirements.txt
py -3.12 -m venv app-build\.venv
app-build\.venv\Scripts\python.exe -m pip install --require-hashes -r scripts\win\requirements-lock.txt
```

The build lock targets Windows x64 and CPython 3.12. Keep other tools out of the build environment so the license inventory reflects the build dependencies.

## Build and check the calculator page

Install [MSYS2](https://www.msys2.org/). In its UCRT64 shell, install the toolchain:

```sh
pacman -S --needed mingw-w64-ucrt-x86_64-arm-none-eabi-toolchain \
  mingw-w64-ucrt-x86_64-boost mingw-w64-ucrt-x86_64-gcc make git patch
```

Back in Command Prompt:

```bat
scripts\win\build-calc.cmd page
bridge\.venv\Scripts\python.exe scripts\check-zehn.py src\page\nspire_ai.tns
bridge\.venv\Scripts\python.exe scripts\check-page-memory-budget.py src\page\nspire_ai.tns
bridge\.venv\Scripts\python.exe scripts\check-page-syscalls.py
```

The build script fetches the pinned Ndless SDK under `%LOCALAPPDATA%\NspireAI\ndless` by default. The SDK wrapper needs a path without spaces. If you installed MSYS2 outside its default location, set `MSYS2_ROOT` to its install folder. The build prints the page's size and SHA-256 and writes a stamp for the release build.

The page must pass all three checks before anyone loads it on a calculator. The allocation budget is 60,000 bytes. Follow the [hardware safety rules](../CONTRIBUTING.md#hardware-safety).

## Build the Java helper and Windows app

Install TI-Nspire CX CAS Student Software locally. Set `NSPIRE_TI_HOME` to the Student Software directory if discovery fails. Close Student Software before using any NspireAI tools.

The release build compiles the helper with `javac --release 22` against your own TI installation's `lib/*.jar`. Set `JAVA_HOME` or `NSPIRE_JAVAC` if the build cannot find the compiler. The ZIP includes the compiled helper. The app uses TI's JARs and Java runtime from the user's own installation.

From a clean working tree, build the page first, run its checks and make the exact build commit available under tag `v<VERSION>` in the public source repository. Node.js is needed to resolve dependency source downloads for the release notices. Then run:

```bat
app-build\.venv\Scripts\python.exe scripts\win\build-app.py
```

The build verifies the page stamp and the public tag and writes `dist/NspireAI-<VERSION>.zip`. For a local ZIP before the public tag is available, add `--allow-unpublished-tag`. Publish only a build whose source tag points to the exact build commit. Use `--dev` for an unpacked development build. That mode expects fresh helper classes in `bridge/nspire-navnet-helper/build/`, compiled with the same JDK target and TI classpath.

To compile those classes for a development build, set `NSPIRE_TI_HOME` to your
Student Software directory and run this from the repository root with the JDK
on your PATH:

```bat
if not exist bridge\nspire-navnet-helper\build mkdir bridge\nspire-navnet-helper\build
javac --release 22 -cp "%NSPIRE_TI_HOME%\lib\*" -d bridge\nspire-navnet-helper\build ^
  bridge\nspire-navnet-helper\NspireNavnetHelper.java ^
  bridge\nspire-navnet-helper\NspireRemoteControl.java ^
  bridge\nspire-navnet-helper\CalculatorInstall.java
```

`VERSION` holds `MAJOR.MINOR` or `MAJOR.MINOR.PATCH` (for example `2.1.0`).

## Run tests

These tests use fakes for the calculator and TI connection. Run them from the repository root:

```bat
set NSPIREAI_HELLO_SETTLE=0
bridge\.venv\Scripts\python.exe -m unittest discover -s bridge -p "test_*.py"
app-build\.venv\Scripts\python.exe -m unittest desktop.test_core
```

GitHub Actions runs these tests, the OS dump analysis tests and the page syscall check on
every push and pull request (`.github/workflows/ci.yml`). CI can't compile the Java helper
or build the release ZIP, because both need TI's own jars; those are built on a PC with
TI-Nspire Student Software.

[Windows toolchain notes](dev/windows-build.md) · [Test and hardware evidence](dev/test-status.md) · [Third-party notices](../NOTICE.md)
