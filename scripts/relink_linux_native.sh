#!/usr/bin/env bash
# The Release SDK places this script beside the exact PIC inputs used for the link.
set -euo pipefail
cd -- "$(dirname -- "$0")"
clang --target=x86_64-unknown-linux-gnu -fuse-ld=lld -shared -static-libgcc \
    -Wl,-soname,liblsmasnative.so,--version-script=lsmasnative.map \
    -Wl,--exclude-libs,ALL,--gc-sections,-z,defs,-z,text,-z,relro,-z,now,-z,noexecstack -s \
    -o ../liblsmasnative.so ./*.o libdovi.a libavformat.a libavcodec.a libswscale.a libswresample.a \
    libavutil.a libdav1d.a libz.a -lm -ldl -pthread
