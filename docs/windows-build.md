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
