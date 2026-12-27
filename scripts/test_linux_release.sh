#!/usr/bin/env bash
# Exercise the release on its own, including the SDK and corresponding sources.
set -euo pipefail
archive=${1:?Usage: bash scripts/test_linux_release.sh RELEASE.tar.gz}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
tar -xzf "$archive" -C "$work"
(cd "$work" && sha256sum --check --quiet SHA256SUMS)
python3 "$(dirname "$0")/verify_linux_native.py" "$work"
cd "$work"
mkdir rebuilt sdk ffmpeg-src
mv relink rebuilt/
bash rebuilt/relink/relink_linux_native.sh
cmp liblsmasnative.so rebuilt/liblsmasnative.so
tar -xf ffmpeg-akarin-linux-x64.tar -C sdk
tar -xf sources.tar ./FFmpeg.tar.gz ./src/LsmasNative/patches ./scripts/test_linux_native.c
clang --target=x86_64-unknown-linux-gnu -std=c11 -O2 -Wall -Wextra -Werror -Iinclude -Isdk/include scripts/test_linux_native.c \
    -L. -Wl,-z,now,-rpath,\$ORIGIN -llsmasnative -o check

# The provider is decode-only. Build a separate fixture CLI from its Akarin sources.
tar -xzf FFmpeg.tar.gz -C ffmpeg-src
(
    cd ffmpeg-src
    git apply ../src/LsmasNative/patches/akarin-ffmpeg-*.patch
    # Only the test encoder links the runner's libx264.
    ./configure --cc="clang -stdlib=platform" --disable-autodetect --disable-debug --disable-doc --disable-everything \
        --enable-gpl --enable-libx264 --enable-indev=lavfi --enable-filter=sine,testsrc2,aresample \
        --enable-protocol=file --enable-muxer=mp4,rawvideo --enable-demuxer=mov \
        --enable-encoder=libx264,aac,rawvideo --enable-decoder=h264,rawvideo,pcm_s16le,aac --enable-parser=h264
    make -s -j5 ffmpeg
)
ffmpeg-src/ffmpeg -v error -f lavfi -i testsrc2=s=160x96:r=24:d=4 \
    -f lavfi -i sine=frequency=523:sample_rate=48000:duration=4 \
    -c:v libx264 -threads:v 1 -g 12 -sc_threshold 0 -pix_fmt yuv420p \
    -c:a aac -aac_pns 0 -movflags +faststart seek-av.mp4
ffmpeg-src/ffmpeg -v error -i seek-av.mp4 -an -vsync 0 -pix_fmt yuv420p -f rawvideo ref.yuv
./check seek-av.mp4 ref.yuv
