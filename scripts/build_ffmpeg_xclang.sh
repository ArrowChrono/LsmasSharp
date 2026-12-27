#!/usr/bin/env bash
# Called by the pinned native build with an unpublished destination.
set -euo pipefail
out=$1 jobs=$2 repo=$3 commit=$4 mov_patch=$5 seek_patch=$6 dav1d_tar=$7 zlib_tar=$8
work=$(mktemp -d -t lsmas-ffmpeg.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir prefix
prefix="$work/prefix"
export CC=clang CXX=clang++ CC_FOR_BUILD=clang CXX_FOR_BUILD=clang++
target=${C_TARGET:?}
if [[ $target == x86_64-unknown-linux-gnu ]]; then
    system=linux
    ffmpeg_args=(--target-os=linux --enable-pic)
else
    system=windows
    ffmpeg_args=(--target-os=mingw32 --windres=llvm-windres)
fi
cat > cross.ini <<EOF
[binaries]
c = ['clang', '--target=$target']
cpp = ['clang++', '--target=$target']
ar = 'llvm-ar'
strip = 'llvm-strip'
windres = 'llvm-windres'
[properties]
needs_exe_wrapper = true
[host_machine]
system = '$system'
cpu_family = 'x86_64'
cpu = 'x86_64'
endian = 'little'
EOF
tar -xf "$dav1d_tar"
meson setup dav1d-build "dav1d-$DAV1D_VERSION" --cross-file cross.ini --default-library=static \
    --buildtype=release --libdir=lib --prefix="$prefix"
ninja -j "$jobs" -C dav1d-build install
tar -xf "$zlib_tar"
(
    cd "zlib-$ZLIB_VERSION"
    if [[ $system == linux ]]; then export CFLAGS="-O3 -fPIC"; fi
    CC="clang --target=$target" AR=llvm-ar RANLIB=llvm-ranlib ./configure --static --prefix="$prefix"
    make -j"$jobs"
    make install
)
# Fetch objects into a private tree even when reusing a local source tree.
git init -q FFmpeg
git -C FFmpeg -c http.version=HTTP/1.1 fetch -q --depth=1 "${LSMAS_FFMPEG_SOURCE:-$repo}" "$commit"
git -C FFmpeg -c core.autocrlf=false switch -q --detach FETCH_HEAD
[[ $(git -C FFmpeg rev-parse HEAD) == "$commit" ]]
git -C FFmpeg -c core.autocrlf=false apply "$mov_patch" "$seek_patch"
cd FFmpeg
export PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig" PKG_CONFIG_PATH="$prefix/lib/pkgconfig"
./configure --prefix=/ --arch=x86_64 "${ffmpeg_args[@]}" --enable-cross-compile \
    --cc="clang --target=$target" --cxx="clang++ --target=$target" --as="clang --target=$target" \
    --ld="clang --target=$target" --host-cc=clang --host-ld=clang --ar=llvm-ar --ranlib=llvm-ranlib \
    --nm=llvm-nm --strip=llvm-strip --x86asmexe=nasm --pkg-config=pkgconf \
    --enable-gpl --enable-version3 --enable-static --disable-shared --enable-avcodec --enable-avformat \
    --enable-swscale --enable-swresample --disable-programs --disable-avdevice --disable-avfilter \
    --disable-encoders --disable-muxers --disable-doc --disable-debug --disable-autodetect --disable-postproc \
    --extra-cflags=-I../prefix/include --extra-ldflags=-L../prefix/lib --enable-libdav1d --enable-zlib
make -j"$jobs"
make install DESTDIR="$prefix"
if [[ $system == linux ]]; then
    licenses="$prefix/share/licenses"
    install -Dm644 -t "$licenses/FFmpeg" COPYING.* LICENSE.md
    install -Dm644 "../dav1d-$DAV1D_VERSION/COPYING" "$licenses/dav1d/COPYING"
    install -Dm644 "../zlib-$ZLIB_VERSION/LICENSE" "$licenses/zlib/LICENSE"
    cp -R "$XCLANG_ROOT/share/licenses/"{glibc,llvm-project/compiler-rt,llvm-project/libunwind} "$licenses/"
    cp config.h "$prefix/lsmas-ffmpeg-config.h"
fi
# All seven static libraries move together when a CI cache is restored on another runner.
python3 - "$prefix" <<'PY'
from pathlib import Path
import sys
prefix = Path(sys.argv[1])
for pc in (prefix / 'lib/pkgconfig').glob('*.pc'):
    lines = pc.read_text().replace(f'-L{prefix}/lib', '-L${libdir}').splitlines()
    variables = {'prefix': '${pcfiledir}/../..', 'libdir': '${prefix}/lib', 'includedir': '${prefix}/include'}
    for i, line in enumerate(lines):
        name, equals, _ = line.partition('=')
        if equals and name in variables:
            lines[i] = f'{name}={variables[name]}'
    pc.write_text('\n'.join(lines) + '\n')
PY
git rev-parse HEAD > "$prefix/lsmas-commit.txt"
printf '%s\n' "$repo" > "$prefix/lsmas-remote.txt"
printf '%s\n' "$DAV1D_VERSION" > "$prefix/dav1d-version.txt"
printf '%s\n' "$ZLIB_VERSION" > "$prefix/zlib-version.txt"
mkdir -p "$out"
cp -R "$prefix/." "$out/"
