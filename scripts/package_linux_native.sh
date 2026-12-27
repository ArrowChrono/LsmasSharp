#!/usr/bin/env bash
# Run inside the same tool environment as the build, including on cache hits.
set -euo pipefail
work=$1 stage=$2 sdk=$3 dovi=$4
docs=$(rustc --print sysroot)/share/doc/rust
mkdir -p "$stage/licenses/rust"
cp -R "$docs/licenses" "$docs/COPYRIGHT-library.html" "$stage/licenses/rust/"
crate="dovi_tool-libdovi-$LIBDOVI_VERSION/dolby_vision"
tar -xf "$dovi" -C "$work" "$crate"
(cd "$work/$crate" && cargo vendor --quiet --locked "$work/sources/vendor")

archive() {
    tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --mode=go=rX,u=rwX -cf "$2" -C "$1" .
}
archive "$sdk" "$stage/ffmpeg-akarin-linux-x64.tar"
archive "$work/sources" "$stage/sources.tar"
