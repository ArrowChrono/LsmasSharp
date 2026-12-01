#!/usr/bin/env bash
# Compatibility entry for callers of the previous FFmpeg build script.
set -euo pipefail
script_dir=$(cd "$(dirname "$0")" && pwd)
prefix=$(realpath -m "${1:?expected an FFmpeg prefix path}")
jobs=${2:-0}
args=(--ffmpeg-only --ffmpeg-prefix "$prefix")
if (( jobs > 0 )); then args+=(--jobs "$jobs"); fi
if [[ ${3:-0} == 1 ]]; then args+=(--rebuild-ffmpeg); fi
if (( $# > 3 )); then
    commit=$(python3 "$script_dir/build_akarin_native.py" --github-env | sed -n 's/^FFMPEG_COMMIT=//p')
    repo=${4:-https://github.com/AkarinVS/FFmpeg}
    ref=${5:-lsmas}
    if [[ ${repo%.git} != https://github.com/AkarinVS/FFmpeg || $ref != lsmas && $ref != "$commit" || -n ${6:-} ]]; then
        echo 'The Akarin release recipe requires its pinned FFmpeg revision and LWLibav backend.' >&2
        exit 2
    fi
fi
exec python3 "$script_dir/build_akarin_native.py" "${args[@]}"
