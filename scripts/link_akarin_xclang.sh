#!/usr/bin/env bash
set -euo pipefail
native=$1 common=$2 ffmpeg=$3 dovi=$4 version_header=$5 out=$6 config=$7 jobs=$8
work=$(mktemp -d -t lsmas-link.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
cc=(clang "--target=${C_TARGET:?}")
flags=(-ffunction-sections -fdata-sections -D_FILE_OFFSET_BITS=64
    -DLSMAS_NATIVE_EXPORTS=1 -DXXH_INLINE_ALL -Wno-deprecated-declarations
    -I"$native" -I"$ffmpeg/include" -I"$common" -I"$dovi/include" -include "$version_header")
if [[ $C_TARGET == x86_64-unknown-linux-gnu ]]; then
    flags+=(-fPIC -pthread -march=x86-64 "-ffile-prefix-map=$native=LsmasNative"
        "-ffile-prefix-map=$common=common" "-ffile-prefix-map=$work=.")
else
    flags+=(-g -gcodeview -D_CRT_SECURE_NO_WARNINGS=)
fi
if [[ "$config" == release ]]; then flags+=(-O3 -DNDEBUG); else flags+=(-O0); fi
sources=("$native/lsmas_native.c" "$native/lsmas_dovi_cache.c" "$native/lsmas_dovi_rpu.c")
for name in utils osdep decode lwlibav_dec lwlibav_video lwlibav_audio lwindex video_output audio_output resample xxhash; do
    sources+=("$common/$name.c")
done
if [[ -f "$common/qsv.c" ]]; then sources+=("$common/qsv.c"); fi
printf '%s\0' "${sources[@]}" | xargs -0 -P "$jobs" -n 1 "${cc[@]}" "${flags[@]}" -c
if [[ $C_TARGET == x86_64-unknown-linux-gnu ]]; then
    mkdir -p "$out/relink"
    cp ./*.o "$dovi/lib/libdovi.a" "$ffmpeg"/lib/*.a "$native/lsmasnative.map" "$out/relink/"
    cp "$(dirname "$0")/relink_linux_native.sh" "$out/relink/"
    bash "$out/relink/relink_linux_native.sh"
    exit 0
fi
"${cc[@]}" -fuse-ld=lld -shared -Wl,--gc-sections,--pdb=lsmasnative.pdb -o lsmasnative.dll ./*.o \
    "$dovi/lib/libdovi.a" -L"$ffmpeg/lib" -lavformat -lavcodec -lswscale -lswresample -lavutil -ldav1d -lz \
    -lunwind -lkernel32 -lntdll -luserenv -ldbghelp -lbcrypt -lcrypt32 -lncrypt -lws2_32 -lsecur32 \
    -lole32 -luser32 -lshell32 -ladvapi32
mkdir -p "$out/.debug"
llvm-objcopy --only-keep-debug lsmasnative.dll "$out/.debug/lsmasnative.dll.debug"
llvm-objcopy --strip-debug --add-gnu-debuglink="$out/.debug/lsmasnative.dll.debug" lsmasnative.dll "$out/lsmasnative.dll"
cp lsmasnative.pdb "$out/"
