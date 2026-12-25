# shellcheck shell=bash
# Source before running HakiOS's scripts on macOS:  source tools/hakios-macos-env.sh
# HakiOS's scripts are written for Linux. On macOS they need:
#   - no PATH entry with braces: XNU's doconf is csh and brace-expands $path ("Missing '}'")
#   - GNU coreutils, sed, grep, find, tar before the BSD ones (stat -c, sed -z, ...)
#   - Homebrew's Python 3.12, and 7-Zip 26 as 7z (p7zip 17 cannot read APFS)
#   - for the QEMU tests only: LLVM's clang and lld in one directory, given as
#     XNU_CLANG_DIR="$HAKIOS_LLVM" make qemu   (set globally it would change the kernel's compiler)
# Their scripts that use bash 4 features (#!/bin/bash) still fail on macOS: run those with
# /opt/homebrew/bin/bash, and make check in tools/Dockerfile.hakios.
_root=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)
HAKIOS_LLVM=$_root/build/hakios-toolchain/llvm
_shims=$_root/build/hakios-toolchain/shims
mkdir -p "$HAKIOS_LLVM" "$_shims"
for _f in /opt/homebrew/opt/llvm/bin/*; do ln -sf "$_f" "$HAKIOS_LLVM/"; done
for _f in ld64.lld ld.lld lld lld-link; do ln -sf "/opt/homebrew/bin/$_f" "$HAKIOS_LLVM/$_f"; ln -sf "/opt/homebrew/bin/$_f" "$_shims/$_f"; done
ln -sf /opt/homebrew/bin/7zz "$_shims/7z"
PATH=$(printf '%s' "$PATH" | tr ':' '\n' | grep -v '[{}]' | paste -sd: -)
for _g in gnu-tar findutils grep gnu-sed coreutils; do PATH="/opt/homebrew/opt/$_g/libexec/gnubin:$PATH"; done
PATH="$_shims:/opt/homebrew/opt/python@3.12/libexec/bin:$PATH:/opt/homebrew/bin"
export PATH HAKIOS_LLVM
unset _root _shims _f _g
