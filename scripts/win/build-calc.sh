#!/bin/bash
# Build the calculator programs natively on Windows under MSYS2 UCRT64.
#   scripts/win/build-calc.cmd            (from cmd/PowerShell), or
#   MSYSTEM=UCRT64 bash -l scripts/win/build-calc.sh [page|osdump|all]
#
# Prerequisites (once):
#   pacman -S --needed mingw-w64-ucrt-x86_64-arm-none-eabi-toolchain \
#     mingw-w64-ucrt-x86_64-boost mingw-w64-ucrt-x86_64-gcc make git patch
#
# The Ndless SDK lives outside the repository, in a path without spaces
# (the SDK's wrapper scripts do not quote paths): %LOCALAPPDATA%\NspireAI.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# The MSYS2 login shell does not always inherit LOCALAPPDATA; ask Windows (CSIDL 28).
CACHE="$(cygpath -u "${NSPIREAI_WIN_CACHE:-$(cygpath -u -F 28)/NspireAI}")"
NDLESS="$CACHE/ndless"
SDK="$NDLESS/ndless-sdk"
NDLESS_REV=9484d8da7c7a4dde9766138c2e42e1d1e3acfcd4
TARGET="${1:-all}"

case "$CACHE" in *" "*) echo "SDK path must not contain spaces: $CACHE" >&2; exit 2;; esac
command -v arm-none-eabi-gcc >/dev/null || { echo "arm-none-eabi-gcc missing; run from MSYS2 UCRT64 (see header)" >&2; exit 2; }

# 1. Ndless at the pinned revision, LF line endings.
if [ ! -d "$NDLESS/.git" ]; then
  git -c core.autocrlf=false clone -q https://github.com/ndless-nspire/Ndless.git "$NDLESS"
  git -C "$NDLESS" config core.autocrlf false
fi
if [ "$(git -C "$NDLESS" rev-parse HEAD)" != "$NDLESS_REV" ]; then
  git -C "$NDLESS" fetch -q origin
  git -C "$NDLESS" checkout -q --detach "$NDLESS_REV"
fi
git -C "$NDLESS" -c core.autocrlf=false submodule update -q --init --recursive

# 2. Git for Windows checks symlinks out as text files holding the target.
git -C "$NDLESS" ls-files -s | awk '$1=="120000"{print $4}' | grep '^ndless-sdk/\(bin\|tools\)/' |
while read -r link; do
  f="$NDLESS/$link"
  [ -f "$f" ] && [ "$(wc -c < "$f")" -lt 200 ] && ! head -c 2 "$f" | grep -q '#!' || continue
  target="$(dirname "$f")/$(cat "$f")"
  [ -f "$target" ] && cp "$target" "$f"
done

# 3. The two SDK fixes upstream's Docker build applies.
grep -q 'DPATH_MAX=1024' "$SDK/libsyscalls/Makefile" ||
  sed -i 's/-D_TINSPIRE /-D_TINSPIRE -DPATH_MAX=1024 /g' "$SDK/libsyscalls/Makefile"
sed -i 's/KEEP(\*(SORT_BY_INIT_PRIORITY(REVERSE(\.fini_array\.\*))))/KEEP(*(.fini_array.*))/' "$SDK/system/ldscript"

# 4. SDK libraries and tools (make skips what is up to date).
export PATH="$ROOT/scripts/win/bin:$SDK/bin:$PATH"
log="$CACHE/sdk-build.log"
: > "$log"
for d in thirdparty libsyscalls libndls tools/zehn_loader; do
  if ! make -C "$SDK/$d" all >> "$log" 2>&1; then
    tail -30 "$log"; echo "SDK build failed in $d (full log: $log)" >&2; exit 1
  fi
done

# genzehn writes the Zehn header from packed bitfield structs (zehn.h).  MinGW
# gcc defaults to the Microsoft bitfield layout, which makes every relocation
# and flag entry 8 bytes instead of 4: the loader then reads garbage (seen on
# the handheld as "requires at least ndless 734003.2.0").  Build it with the
# GCC layout and prove the entry sizes first.
genzehn_flags="-mno-ms-bitfields -Wall -Wextra -std=c++11"
printf '#include "zehn.h"\nstatic_assert(sizeof(Zehn_header) == 32 && sizeof(Zehn_reloc) == 4 && sizeof(Zehn_flag) == 4, "Zehn layout");\n' |
  g++ $genzehn_flags -I "$SDK/include" -x c++ -fsyntax-only - || { echo "Zehn structs have the wrong layout" >&2; exit 1; }
if [ ! -f "$SDK/bin/genzehn.exe" ] || [ "$SDK/tools/genzehn/genzehn.cpp" -nt "$SDK/bin/genzehn.exe" ] ||
   [ "$0" -nt "$SDK/bin/genzehn.exe" ]; then
  (cd "$SDK/tools/genzehn" && g++ $genzehn_flags -I elfio-3.2 genzehn.cpp -lboost_program_options-mt -lz -o ../../bin/genzehn.exe) >> "$log" 2>&1 ||
    { tail -30 "$log"; echo "genzehn build failed" >&2; exit 1; }
fi

# 5. Calculator programs.
report() {
  py -3 "$(cygpath -w "$ROOT/scripts/check-zehn.py")" "$@" || { echo "refusing malformed .tns" >&2; exit 1; }
  for f in "$@"; do printf '%s  %6d bytes  %s\n' "$(sha256sum "$f" | cut -d' ' -f1)" "$(wc -c < "$f")" "${f#$ROOT/}"; done
}
build_page() {
  local stamp_tool sources output
  stamp_tool="$(cygpath -w "$ROOT/scripts/win/page-stamp.py")"
  rm -f "$ROOT/src/page/nspire_ai.tns.stamp"
  sources="$(py -3 "$stamp_tool" sources)"
  sources="${sources%$'\r'}"  # Windows Python stdout uses CRLF.
  make -C "$ROOT/src/page" clean -s
  if ! output="$(make -C "$ROOT/src/page" all -s NAVNET_INCLUDE="$SDK/NavNet/include" \
                    FONT_INCLUDE="$SDK/thirdparty/nspire-io/common" 2>&1)"; then
    printf '%s\n' "$output" >&2
    return 1
  fi
  if [ -n "$output" ]; then printf '%s\n' "$output" | grep -v 'RWX permissions' || true; fi
  report "$ROOT/src/page/nspire_ai.tns" "$ROOT/src/page/nspire_ai_dev.tns"
  py -3 "$stamp_tool" write "$sources"
}
build_osdump() {
  make -C "$ROOT/src/probes/osdump" clean all -s NAVNET_INCLUDE="$SDK/NavNet/include" 2>&1 |
    grep -v 'RWX permissions\|neither old\|lcd-blit false' || true
  [ -f "$ROOT/src/probes/osdump/osdump.tns" ] || { echo "osdump build failed" >&2; exit 1; }
  report "$ROOT/src/probes/osdump/osdump.tns"
}
case "$TARGET" in
  page) build_page ;;
  osdump) build_osdump ;;
  all) build_page; build_osdump ;;
  *) echo "usage: $0 [page|osdump|all]" >&2; exit 2 ;;
esac
