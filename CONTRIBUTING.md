# Contribute to NspireAI

Open an issue for a bug or a proposed change. For a bug, include the app version, Windows version, calculator model and OS, what you did and what you expected. Review logs before sharing them. Use private reporting for security problems. [Issues](https://github.com/InxlingGamer/NspireAI/issues) · [Security policy](SECURITY.md)

Keep pull requests focused. Describe the change and the checks you ran, including any hardware checks. Use a short, imperative commit subject such as `Fix calculator setup link`. There is no DCO or CLA.

## Run tests

Set up the two Python environments in [BUILDING.md](docs/BUILDING.md#set-up-python). In Command Prompt at the repository root:

```bat
set NSPIREAI_HELLO_SETTLE=0
bridge\.venv\Scripts\python.exe -m unittest discover -s bridge -p "test_*.py"
app-build\.venv\Scripts\python.exe -m unittest desktop.test_core
```

## Hardware safety

- Never load a page build unless it passes `check-zehn.py`, the page memory budget and the page syscall check. Never load custom Ndless runtimes. [Build and check the page](docs/BUILDING.md#build-and-check-the-calculator-page)
- Never call an OS function that is outside the OS 6.4.0.74 symbol list. [Syscall check](scripts/check-page-syscalls.py)
- The Ndless syscall handler is not reentrant. Only the page task may make Ndless syscalls. The NavNet callback task uses direct OS calls only. It must avoid `malloc`, `free`, `printf`, touchpad calls and SDK syscalls.
- Include long input and many previews in hardware tests. Short strings alone cannot cover those cases.
- Never stop the bridge or copy files while the page may be open. Close it with **Esc** first.
- The page loop must never close or write to the callback's channel.
- Close TI-Nspire Student Software before using any NspireAI tool.
- If the calculator freezes, press its rear reset button. Open **Home → My Documents → ndless** and run `ndless_installer_4.5.5-6.2.0-6.4.0` again. [Reset and recovery](docs/INSTALL.md#reset-and-recovery)

[Developer notes and test evidence](docs/dev/README.md)
