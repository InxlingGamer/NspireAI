# Windows toolchain and host notes

See [Building](../BUILDING.md) for the current build and test commands.
The native calculator toolchain was verified on 2026-10-23 on Windows 10,
using MSYS2 UCRT64, arm-none-eabi-gcc 16.2.0 and newlib 4.6.

## Differences from upstream's Docker build

| Item | Upstream Docker | Windows |
| --- | --- | --- |
| Compiler | Debian arm-none-eabi-gcc 12.2, newlib 3.3 | MSYS2 arm-none-eabi-gcc 16.2, newlib 4.6 |
| Linking | `nspire-gcc -fuse-ld=gold` runs the SDK's linker script | `scripts/win/bin/nspire-ld` calls the SDK script and passes GCC's library directories |
| Allocator | libsyscalls provides `_malloc_r` and related symbols | Force the libsyscalls symbols with `-u` to avoid newlib's separate `_sbrk` allocator |
| `_fini` | No reference | Weak stub in `scripts/win/stubs.S` for newlib's `__libc_fini_array` |
| SDK symlinks | Real symlinks | Copied files because Git for Windows can check out symlinks as text |

The recorded Windows page allocation was 50,385 bytes. The upstream Debian
build used about 50,224 bytes. The budget is 60,000 bytes. These are historical
measurements. Run all current page checks before loading a new build.

## Host runtime

- The Windows bridge uses TI's Java runtime and native NavNet libraries.
  The helper starts in TI's `lib` directory so TI's library can load
  `./connectors`. `NSPIRE_HOST_JAVA` can override the Java executable.
- TI discovery uses `NSPIRE_TI_HOME`, the default Student Software install
  path, then Windows uninstall registry entries. An invalid explicit
  override is an error.
- The launcher waits for a present `VID_0451&PID_E022` handheld.
  `NSPIRE_USB_WAIT_SECONDS` bounds that wait. Close Student Software before
  starting the bridge.
- The Windows helper starts its own RemoteNavnetServer. Cleanup preserves
  preexisting servers and targets servers owned by the helper. When the helper
  dies, the bridge retries with backoff and preserves the page host and chats.
- The control endpoint binds to `127.0.0.1`. The port and token live in the
  local data folder. A stale endpoint is not permission to kill a process.
  The OS releases the instance lock when its owner exits.

## Updating the app dependency lock

Freeze the tested build environment. Generate hashes with pip-tools in a
separate environment, so pip-tools does not enter the build's license
inventory. Use `scripts/win/requirements-build.txt` as input and
`scripts/win/requirements-lock.txt` as output. Verify install with
`--require-hashes` in a fresh Windows x64 CPython 3.12 environment.

[Current build guide](../BUILDING.md) · [ChatGPT sign-in](../chatgpt-sign-in.md)
