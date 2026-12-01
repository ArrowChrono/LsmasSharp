#!/usr/bin/env bash
set -euo pipefail
native=$1 common=$2 ffmpeg=$3 dovi=$4 version_header=$5 out=$6 config=$7 jobs=$8
work=$(mktemp -d -t lsmas-link.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
cc=(clang --target=x86_64-w64-mingw32)
flags=(-g -gcodeview -ffunction-sections -fdata-sections -D_FILE_OFFSET_BITS=64 -D_CRT_SECURE_NO_WARNINGS=
    -DLSMAS_NATIVE_EXPORTS=1 -DXXH_INLINE_ALL -Wno-deprecated-declarations
    -I"$native" -I"$ffmpeg/include" -I"$common" -I"$dovi/include" -include "$version_header")
if [[ "$config" == release ]]; then flags+=(-O3 -DNDEBUG); else flags+=(-O0); fi
sources=("$native/lsmas_native.c" "$native/lsmas_dovi_cache.c" "$native/lsmas_dovi_rpu.c")
for name in utils osdep decode lwlibav_dec lwlibav_video lwlibav_audio lwindex video_output audio_output resample xxhash; do
    sources+=("$common/$name.c")
done
if [[ -f "$common/qsv.c" ]]; then sources+=("$common/qsv.c"); fi
printf '%s\0' "${sources[@]}" | xargs -0 -P "$jobs" -n 1 "${cc[@]}" "${flags[@]}" -c
"${cc[@]}" -fuse-ld=lld -shared -Wl,--gc-sections,--pdb=lsmasnative.pdb -o lsmasnative.dll *.o \
    "$dovi/lib/libdovi.a" -L"$ffmpeg/lib" -lavformat -lavcodec -lswscale -lswresample -lavutil -ldav1d -lz \
    -lunwind -lkernel32 -lntdll -luserenv -ldbghelp -lbcrypt -lcrypt32 -lncrypt -lws2_32 -lsecur32 \
    -lole32 -luser32 -lshell32 -ladvapi32
mkdir -p "$out/.debug"
llvm-objcopy --only-keep-debug lsmasnative.dll "$out/.debug/lsmasnative.dll.debug"
llvm-objcopy --strip-debug --add-gnu-debuglink="$out/.debug/lsmasnative.dll.debug" lsmasnative.dll "$out/lsmasnative.dll"
cp lsmasnative.pdb "$out/"
