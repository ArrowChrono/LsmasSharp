#!/usr/bin/env bash
set -euo pipefail

die() { echo "$*" >&2; exit 1; }
[[ $# == 3 ]] || die "Usage: bash $0 SOURCE_TARBALL EMPTY_STAGING_PREFIX JOBS"
[[ $3 =~ ^[1-9][0-9]*$ ]] || die 'JOBS must be a positive integer.'
: "${LIBDOVI_VERSION:?}" "${LIBDOVI_SHA256:?}" "${LIBDOVI_LOCK_SHA256:?}"
: "${XCLANG_VERSION:?}" "${RUST_VERSION:?}" "${RUST_TARGET:?}" "${CARGO_C_VERSION:?}"
archive=$(realpath -e -- "$1")
mkdir -p -- "$2"
prefix=$(cd -- "$2" && pwd -P)
entry=$(find "$prefix" -mindepth 1 -maxdepth 1 -printf . -quit)
[[ -z $entry ]] || die "Staging directory must be empty: $prefix"
jobs=$3
printf '%s  %s\n' "$LIBDOVI_SHA256" "$archive" | sha256sum --check

TMPDIR=$(realpath -e -- "${TMPDIR:-/tmp}")
export TMPDIR
work=$(mktemp -d -- "$TMPDIR/lsmas-libdovi.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
crate="dovi_tool-libdovi-$LIBDOVI_VERSION/dolby_vision"
tar -xzf "$archive" -C "$work" "$crate"
(cd -- "$work/$crate" && printf '%s  Cargo.lock\n' "$LIBDOVI_LOCK_SHA256" | sha256sum --check)

if [[ -n ${XCLANG_ROOT:-} ]]; then
    XCLANG_ROOT=$(realpath -e -- "$XCLANG_ROOT")
else
    xclang=$(type -P xclang) || die 'Put xclang on PATH or set XCLANG_ROOT.'
    xclang=$(realpath -e -- "$xclang")
    XCLANG_ROOT=${xclang%/bin/xclang}
fi
export XCLANG_ROOT XCLANG_CACHE_DIR="$work/xclang-cache" RUSTUP_AUTO_INSTALL=0
xclang="$XCLANG_ROOT/bin/xclang"
version=$("$xclang" --version)
[[ ${version%%$'\n'*} == "xclang $XCLANG_VERSION" ]] || die "Expected xclang $XCLANG_VERSION, found $version"
version=$(rustc --version)
[[ $version == "rustc $RUST_VERSION "* ]] || die "Expected rustc $RUST_VERSION, found $version"
version=$(cargo cinstall --version)
[[ ${version%%+*} == "cargo-c $CARGO_C_VERSION" ]] || die "Expected cargo-c $CARGO_C_VERSION, found $version"
target_libdir=$(rustc --target "$RUST_TARGET" --print target-libdir)
[[ -d $target_libdir ]] || die "The selected Rust toolchain needs the $RUST_TARGET target."

cd -- "$work/$crate"
export CARGO_TARGET_DIR="$work/target"
targets=(--target "$RUST_TARGET")
if [[ $RUST_TARGET == x86_64-unknown-linux-gnu ]]; then
    export RUSTFLAGS="-C relocation-model=pic --remap-path-prefix=$work=. --remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo"
else
    targets+=(--target x86_64-unknown-linux-gnu)
fi
"$xclang" cargo fetch --locked "${targets[@]}"

# Build scripts and proc macros need the host linker and its unwind runtime on both targets.
host_linkers=("$XCLANG_CACHE_DIR"/cargo/*/x86_64-unknown-linux-gnu-linker)
[[ ${#host_linkers[@]} == 1 && -x ${host_linkers[0]} ]] || die 'Missing xclang host linker.'
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER="${host_linkers[0]}"
mkdir -- "$work/bin"
cat > "$work/bin/cc" <<'SH'
#!/bin/sh
exec "$CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER" "$@"
SH
chmod +x "$work/bin/cc"
export PATH="$work/bin:$XCLANG_ROOT/bin:$PATH"
"$xclang" cargo cinstall --release --frozen --all-features --library-type staticlib \
    --target "$RUST_TARGET" --jobs "$jobs" --meson-paths --prefix=/ --libdir=lib --includedir=include \
    --destdir "$work/install"

install -Dm644 "$work/install/include/libdovi/rpu_parser.h" "$prefix/include/libdovi/rpu_parser.h"
install -Dm644 "$work/install/lib/libdovi.a" "$prefix/lib/libdovi.a"
install -Dm644 LICENSE "$prefix/share/licenses/libdovi/LICENSE"
