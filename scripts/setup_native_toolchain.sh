#!/usr/bin/env bash
set -euo pipefail

die() { echo "$*" >&2; exit 1; }
[[ $# == 1 && -n $1 ]] || die "Usage: bash $0 INSTALL_DIR"
[[ $(uname -sm) == 'Linux x86_64' ]] || die 'The toolchain requires Linux x86_64.'

recipe=$(python3 -B "$(dirname -- "$0")/build_akarin_native.py" --github-env)
while IFS='=' read -r name value; do
    case "$name" in
        XCLANG_VERSION|XCLANG_SHA256|RUST_VERSION|RUST_TARGET|CARGO_C_VERSION|CARGO_C_SHA256)
            printf -v "$name" '%s' "$value" ;;
    esac
done <<< "$recipe"

rustup=$(type -P rustup || printf '%s\n' "$HOME/.cargo/bin/rustup")
[[ -x $rustup ]] || die 'Install rustup before running this script.'
rustup=$(realpath -s -- "$rustup")
mkdir -p -- "$1"
install_dir=$(cd -- "$1" && pwd -P)
# Serialize publication of the two tool directories and the matching environment.
exec 9<"$install_dir"
flock 9
# The stable aliases may already belong to the user, including a system bin symlink.
if [[ ! -f $install_dir/.lsmas-native-toolchain ]]; then
    for entry in xclang bin env.sh; do
        [[ ! -e $install_dir/$entry && ! -L $install_dir/$entry ]] || die "Existing $install_dir/$entry requires a dedicated INSTALL_DIR."
    done
    touch -- "$install_dir/.lsmas-native-toolchain"
fi
work=$(mktemp -d -- "$install_dir/.setup.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p -- "$install_dir/packages" "$install_dir/downloads"

install_archive() {
    local package=$1 sha=$2 url=$3 strip=$4
    [[ $sha =~ ^[0-9a-f]{64}$ ]] || die "Invalid SHA-256 for $package."
    local dest="$install_dir/packages/$package-$sha"
    [[ ! -d $dest ]] || return 0
    local archive="$install_dir/downloads/$package-$sha"
    if [[ ! -f $archive ]] || ! printf '%s  %s\n' "$sha" "$archive" | sha256sum --check --status; then
        curl --fail --location --silent --show-error --retry 3 --connect-timeout 15 --max-time 900 \
            --output "$work/archive" "$url"
        (cd -- "$work" && printf '%s  archive\n' "$sha" | sha256sum --check)
        mv -T -- "$work/archive" "$archive"
    fi
    mkdir -- "$work/unpacked"
    tar -xf "$archive" --strip-components="$strip" -C "$work/unpacked"
    mv -T -- "$work/unpacked" "$dest"
}

host=x86_64-unknown-linux-gnu
export RUSTUP_HOME="$install_dir/rustup" RUSTUP_TOOLCHAIN="$RUST_VERSION-$host"
export CARGO_HOME="$install_dir/cargo-home" XCLANG_ROOT="$install_dir/xclang" XCLANG_CACHE_DIR="$install_dir/xclang-cache"
for link in "$XCLANG_ROOT" "$install_dir/bin"; do
    [[ ! -e $link || -L $link ]] || die "Existing path $link requires a dedicated INSTALL_DIR."
done
install_archive xclang "$XCLANG_SHA256" \
    "https://github.com/clice-io/xclang/releases/download/$XCLANG_VERSION/xclang-$XCLANG_VERSION-$host.tar.xz" 1
install_archive cargo-c "$CARGO_C_SHA256" \
    "https://github.com/lu-zero/cargo-c/releases/download/v$CARGO_C_VERSION/cargo-c-x86_64-unknown-linux-musl.tar.gz" 0

# A versioned toolchain and a private rustup home keep the user's default toolchain intact.
if [[ ! -x $RUSTUP_HOME/toolchains/$RUSTUP_TOOLCHAIN/bin/rustc ]]; then
    "$rustup" toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --no-self-update
fi
"$rustup" target add "$RUST_TARGET" --toolchain "$RUSTUP_TOOLCHAIN"
cargo=$("$rustup" which --toolchain "$RUSTUP_TOOLCHAIN" cargo)
rust_bin=$(dirname -- "$cargo")
rustup_bin=$(dirname -- "$rustup")
xclang_pkg="packages/xclang-$XCLANG_SHA256"
cargo_c_pkg="packages/cargo-c-$CARGO_C_SHA256"
xclang_info=$(XCLANG_ROOT="$install_dir/$xclang_pkg" "$install_dir/$xclang_pkg/bin/xclang" --version)
rust_info=$("$rust_bin/rustc" --version)
cargo_c_info=$("$install_dir/$cargo_c_pkg/cargo-cinstall" cinstall --version)
[[ ${xclang_info%%$'\n'*} == "xclang $XCLANG_VERSION" ]] || die "Expected xclang $XCLANG_VERSION, found $xclang_info"
[[ $rust_info == "rustc $RUST_VERSION "* ]] || die "Expected rustc $RUST_VERSION, found $rust_info"
[[ ${cargo_c_info%%+*} == "cargo-c $CARGO_C_VERSION" ]] || die "Expected cargo-c $CARGO_C_VERSION, found $cargo_c_info"
printf '%s\n' "$xclang_info" "$rust_info" "$cargo_c_info"
ln -sfnT -- "$xclang_pkg" "$XCLANG_ROOT"
ln -sfnT -- "$cargo_c_pkg" "$install_dir/bin"
paths="$install_dir/bin:$XCLANG_ROOT/bin:$rust_bin:$rustup_bin"

vars=(XCLANG_ROOT XCLANG_CACHE_DIR RUSTUP_HOME RUSTUP_TOOLCHAIN CARGO_HOME)
{
    for var in "${vars[@]}"; do printf 'export %s=%q\n' "$var" "${!var}"; done
    printf 'export PATH=%q:"$PATH"\n' "$paths"
} > "$work/env.sh"
mv -T -- "$work/env.sh" "$install_dir/env.sh"
if [[ -n ${GITHUB_ENV:-} ]]; then
    for var in "${vars[@]}"; do printf '%s=%s\n' "$var" "${!var}"; done >> "$GITHUB_ENV"
fi
if [[ -n ${GITHUB_PATH:-} ]]; then
    # The Actions runner prepends the last line first.
    printf '%s\n' "$rustup_bin" "$rust_bin" "$XCLANG_ROOT/bin" "$install_dir/bin" >> "$GITHUB_PATH"
fi
printf 'To use this toolchain in Bash, run: source %q\n' "$install_dir/env.sh"
