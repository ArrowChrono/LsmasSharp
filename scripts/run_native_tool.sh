#!/usr/bin/env bash
# The Python entry runs this in Linux, including for Windows callers via WSL.
set -euo pipefail
if [[ -n "${LSMAS_TOOLCHAIN_DIR:-}" ]] || { [[ -z "${XCLANG_ROOT:-}" ]] && ! command -v xclang >/dev/null; }; then
    tool_dir=${LSMAS_TOOLCHAIN_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/lsmassharp/native-toolchain}
    if [[ ! -r "$tool_dir/env.sh" ]]; then
        echo "Prepare the pinned tools with bash scripts/setup_native_toolchain.sh '$tool_dir'" >&2
        exit 1
    fi
    source "$tool_dir/env.sh"
fi
if [[ -z "${XCLANG_ROOT:-}" ]]; then
    XCLANG_ROOT=$(dirname "$(dirname "$(readlink -f "$(command -v xclang)")")")
fi
export XCLANG_ROOT PATH="$XCLANG_ROOT/bin:$PATH"
version=$("$XCLANG_ROOT/bin/xclang" --version)
if [[ "${version%%$'\n'*}" != "xclang $XCLANG_VERSION" ]]; then
    echo "Expected xclang $XCLANG_VERSION, found $version" >&2
    exit 1
fi
clang_version=$("$XCLANG_ROOT/bin/clang" -dumpversion)
lld_info=$("$XCLANG_ROOT/bin/ld.lld" --version)
read -r linker lld_version _ <<< "$lld_info"
if [[ $clang_version != "$LLVM_VERSION" || $linker != LLD || $lld_version != "$LLVM_VERSION" ]]; then
    echo "Expected LLVM $LLVM_VERSION in $XCLANG_ROOT, found clang $clang_version and $lld_info" >&2
    exit 1
fi
exec bash "$@"
