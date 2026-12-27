# Third-party notices

This repository builds and/or integrates with third-party projects. Their licenses apply to those components, and may impose additional obligations when you distribute binaries.

## This repository

- License: GPL-3.0-or-later (see `LICENSE`)
- Note: the effective license obligations for distributed binaries depend on the full dependency closure and build configuration (especially FFmpeg).

## L-SMASH-Works

- Repo: `https://github.com/AkarinVS/L-SMASH-Works`
- License: ISC (see headers in upstream sources, e.g. `common/audio_output.c`). The bundled xxHash implementation uses the BSD 2-Clause license. The Linux release includes the upstream notices in `licenses/L-SMASH-Works.txt`.

## FFmpeg

- Repo: `https://github.com/AkarinVS/FFmpeg` (branch: `lsmas`)
- Used as: native dependency for demux/codec/scale/resample, linked into `lsmasnative.dll` and `liblsmasnative.so`.
- License: FFmpeg is LGPL/GPL depending on configuration and enabled components.
  - The provided build scripts enable `--enable-gpl --enable-version3`, so either native library built via these scripts is expected to be subject to GPLv3-or-later terms (at minimum for the combined work).
  - If you change FFmpeg configuration to an LGPL-only build, the resulting distribution obligations may differ.

## dav1d and zlib

Both Akarin builds use [dav1d](https://github.com/videolan/dav1d) for AV1 decoding and [zlib](https://github.com/madler/zlib) for compression. The Linux release includes their upstream license texts under `licenses/dav1d` and `licenses/zlib`.

## libdovi

Both Akarin builds statically link libdovi 3.4.0, copyright © 2026 quietvoid, under the MIT license. The build verifies the upstream source archive, builds the Rust static library and generates the C header with cargo-c. The native artifact includes the upstream license as `libdovi-LICENSE.txt` on Windows and `licenses/libdovi-LICENSE.txt` on Linux. The Linux package preserves the Rust standard library notices in `licenses/rust/`. Its `sources.tar` includes the locked Cargo dependency sources and notices in `vendor/`. [Upstream source and license](https://github.com/quietvoid/dovi_tool/tree/libdovi-3.4.0/dolby_vision)

## Linux toolchain runtimes

The Linux build links compiler-rt and libunwind from the pinned xclang toolchain and uses glibc dynamically. The `compiler-rt`, `libunwind` and `glibc` notices are under `share/licenses/` in the SDK and `licenses/` in the release.

## NuGet package note

The `MIR.LsmasSharp` NuGet package is managed-only and does not bundle native binaries. If you distribute either native library (or an app that includes it), ensure you comply with the licenses of the native dependencies you link to (FFmpeg, etc.).
