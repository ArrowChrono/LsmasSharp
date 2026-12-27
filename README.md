# LsmasSharp

LsmasSharp is a .NET video/audio provider that ports the `LWLibavSource` and `LWLibavAudioSource` behavior from L-SMASH-Works into a standalone library. It does not require VapourSynth at runtime. The managed NuGet package is native-free; applications load `lsmasnative` explicitly when they need decoding.

The Windows and Linux x64 native builds use the same Akarin forks of L-SMASH-Works and FFmpeg. The H-O backend, its build instructions and its submodule pins are archived on the `core/hoe` branch.

## Video frame output

Use `LsmasSharpFrameOutputFormat.Yuv420P8` with `GetFrameLayout`, `GetFrame` or `CopyFrame` to request contiguous 8-bit I420 in Y, U, V order. The frame width and height must be even. The Y stride defaults to the visible width. A custom Y stride must be even and at least that width. Each chroma plane has half the width, height and stride of the Y plane.

`LsmasSharpRuntimeVersions.SupportedApiVersion` identifies the newest native API exposed by the binding. Native API 1.1.0 added `Yuv420P8`. Applications that load different 1.x builds can check `LsmasSharpRuntimeVersions.GetNativeApiVersion() >= 0x010100` before requesting it. On API 1.0, `Native`, `Gray8`, `Bgra`, `Rgba` and `Gray8Padded16` remain available. Requesting `Yuv420P8` on that version raises `InvalidOperationException` with the native unsupported-format error.

Run the managed layout and pixel check against a native 1.1 build with the .NET 10 SDK.

```shell
dotnet run --file scripts/test_yuv420p8.cs -- artifacts/native/win-x64
```

## Native audio read contract

The Akarin build excludes declared codec priming and
trailing padding, preserves A/V alignment after that trim, and includes the actual
samples emitted when the output resampler drains at EOF. Reads outside this
timeline still return successful silence. A decoder that cannot produce the
requested in-range samples returns `-1`; discard the entire destination buffer
and retry the complete range if appropriate.

Fresh random reads apply indexed codec priming once, including AAC and Opus
after a negative A/V offset. MOV tail probing and rewinding preserve the same
sample range when audio begins after video. The FFmpeg MOV patch calculates
the stream end from its start plus duration instead of treating duration as an
absolute timestamp.

Returning to the first AAC packet reinitializes a previously used decoder:
AAC flush alone preserves window history that can change retained priming
samples. Middle seeks and sequential reads retain their usual decoder path.

The build applies its FFmpeg and L-SMASH-Works patches to private source copies.
The native library keeps coded frame lengths in the on-disk index and applies gapless
metadata when opening it. For Vorbis in Ogg and Matroska/WebM, the first
packet at open or after a seek primes the decoder's overlap window and emits
no PCM. Ogg uses the final page's granule position to locate the end of the
PCM. Matroska applies any discard padding on the final block.
The native library exposes API 1.1.0.
Use the native release, Git revision and build manifest to identify the audio fixes.

Lossy decoder synthesis state can make independently sought PCM differ from a
continuous decode, notably AAC perceptual noise substitution. This contract
preserves valid sample ranges and reports real failures; it does not promise
bit-identical synthesis across arbitrary decoder seeks.

## Dolby Vision preview with Akarin

For HEVC sources with Dolby Vision metadata, Akarin decodes the base layer and exposes each picture's resolved mapping and display metadata through `lsmas_video_frame_get_dovi_metadata`. Frame requests can arrive in any order. Profile 7 FEL reconstruction is outside this preview path.

A fresh `.lwi` collects in-band RPUs during the regular HEVC packet scan, including the first RPU that appears midstream. With caching enabled, resolved metadata is stored in a separate `.lwi.dovi` companion. When an existing `.lwi` is reused, the container configuration or an RPU in a packet needed for decoding identifies Dolby Vision. The first frame request that needs the metadata can rebuild a missing or invalid companion in one pass. This also works on a direct seek. Ordinary HEVC requires no additional packet reads and produces no companion. The standard index remains compatible with the same Akarin L-SMASH-Works index version.

## Native release artifacts

The [akarinvs-native workflow](.github/workflows/akarinvs-win64.yml) builds
Windows and Linux x64 in parallel from the same revision. Run it manually
for a release or let changes to the workflow, scripts or native sources
trigger it. Once all jobs pass, attach both artifacts from that run to the
same GitHub Release. The workflow has read-only repository permissions and
does not publish releases.

- `lsmasnative-win64-akarinvs_<sha16>.zip` contains the Windows DLL and symbols.
- `lsmasnative-linux-x64-akarinvs_<sha16>.tar.gz` contains the shared object,
  headers, SDK, sources, relink inputs, licenses, manifest and `SHA256SUMS`.

Each filename includes the first 16 hex digits of the archive's SHA-256.
Only the default branch saves caches. Linux PIC libraries and Windows
cross-compiled libraries have separate cache keys.

## Reproducible Akarin x64 builds

Both targets use the same xclang distribution, Clang, LLD and Akarin source revisions. The build compiles libdovi 3.4.0 from its verified source archive and Cargo.lock with `xclang cargo` and cargo-c. Windows uses MinGW and the `x86_64-pc-windows-gnullvm` Rust target. Linux uses `x86_64-unknown-linux-gnu` and the glibc sysroot shipped with xclang. The pinned xclang tag identifies the LLVM version and the distribution revision. When updating it, take the Linux x64 archive digest from that tag’s `SHA256SUMS` and update both values together. The build checks the versions of xclang, Clang and LLD before compiling. [Pins](scripts/native_build_common.py) · [xclang releases](https://docs.clice.io/xclang/reference/releases)

Use Linux x86-64 (Ubuntu 24.04 in CI) or Ubuntu in WSL on Windows. Install Python 3.10+, Git, rustup, curl, GNU tar with xz support, binutils, Make, Meson, Ninja, NASM and pkgconf on the Linux side. For the same FFmpeg and dav1d objects as CI, use NASM 3.01 and pass `--rebuild-ffmpeg` after changing assembler versions.

From the repository, prepare the pinned tools in a user-owned directory. The default location below is also used by the Windows entry. Run this command in Linux or WSL.

```sh
tools="${XDG_CACHE_HOME:-$HOME/.cache}/lsmassharp/native-toolchain"
bash scripts/setup_native_toolchain.sh "$tools"
source "$tools/env.sh"
```

The default target is `win64`. Build the Windows release with `python scripts/build_akarin_native.py --release`, or use `python3` on Linux. `scripts/build_win64.ps1` also builds the managed solution. For a custom tool directory, source its `env.sh` in Linux, or set `LSMAS_TOOLCHAIN_DIR` in the Linux build environment. To separate dependency preparation and linking, run the following from the repository root.

```powershell
$prefix = "build-deps/ffmpeg-akarin-xclang-win64"
python scripts/build_akarin_native.py --ffmpeg-only --ffmpeg-prefix $prefix --jobs 8
python scripts/build_akarin_native.py --release --skip-ffmpeg --ffmpeg-prefix $prefix
```

FFmpeg, dav1d and zlib share one cache prefix. Its identity includes the xclang distribution, sources, build recipe, and both FFmpeg patches for MOV audio ends and binary seeks. libdovi uses a separate verified prefix that includes its Rust target, lockfile and tool versions. The build verifies the cached static libraries and the libdovi header and license before reuse. The two Akarin source trees are patched in private work directories. Use `--rebuild-ffmpeg` for a clean FFmpeg build and `--lsmas-works-dir PATH` to reuse the pinned objects from an existing Git tree. The older FFmpeg and Zig-named wrapper entry points call the same build. [Cache identities](scripts/build_akarin_native.py)

The default output directory is `artifacts/native/win-x64/`. The release ZIP has the DLL, matching PDB, build manifest and libdovi license at the root. It also includes `.debug/lsmasnative.dll.debug`, the DWARF companion referenced by the stripped DLL. The manifest records the revision, patches, Rust and xclang inputs, and SHA-256 of the DLL and symbol files. CI restores the verified tool downloads, Rust toolchain and compiled prefixes by exact key. The cross-build job checks the ZIP and symbols. The Windows job uses checksum-pinned FFmpeg and FFprobe 9.1 to generate test media, inspect timestamps and decode reference audio for comparison with the extracted DLL. These tools stay on the test runner. [xclang CI guide](https://docs.clice.io/xclang/integrations/ci)

## Linux x86-64 Release

Run the shared build in the prepared shell above. The Linux target always builds Release.

```sh
python3 scripts/build_akarin_native.py --target linux-x64 --release --jobs 5
out=artifacts/native/linux-x64
(cd "$out" && sha256sum -c SHA256SUMS)
python3 scripts/verify_linux_native.py "$out"
```

The build installs one regular `liblsmasnative.so` and its public header
`include/lsmas_native.h` under `artifacts/native/linux-x64/`. Copy just the
shared object into the application's runtime directory. It links FFmpeg,
dav1d, zlib and libdovi as private PIC archives. glibc supplies threading,
math, character conversion and the dynamic loader. The verifier rejects
non-glibc dependencies, symbol requirements above GLIBC_2.43, embedded
search paths and exports outside the public header. It loads the file with
immediate binding and records its ABI and FFmpeg configuration in
`build-manifest.json`. Keep `licenses/`, `sources.tar` and `relink/` with
the release materials. To repeat the link, copy `relink/` to a fresh
directory and run `bash relink/relink_linux_native.sh` there with the same xclang on `PATH`.

Use `--target linux-x64 --ffmpeg-only` to prepare the PIC archives under
`build-deps/ffmpeg-akarin-xclang-linux-x64/`. Set `LSMAS_FFMPEG_SOURCE` to
a local FFmpeg repository to reuse its Git objects. The full release
includes the same SDK in `ffmpeg-akarin-linux-x64.tar`.
Extract it at any prefix and set `PKG_CONFIG_LIBDIR=$prefix/lib/pkgconfig`
with an empty `PKG_CONFIG_PATH` for an isolated `pkgconf --static` lookup.
Use that exact SDK in consumers of borrowed AVFrame pointers. Unmap the
frame before calling `lsmas_video_release_frame` and keep both libraries
loaded until all references have been released.

To repeat the Linux release checks, install the build tools above and
`libx264-dev`, then run `bash scripts/test_linux_release.sh <archive.tar.gz>`.
The script verifies the extracted checksums and ELF, relinks the library
byte for byte and compiles the [smoke test](scripts/test_linux_native.c)
against the packaged headers and SDK. It builds a separate AkarinVS FFmpeg
CLI from the bundled sources to generate and decode an H.264/AAC reference
clip. The test checks audio, random seeks, AVFrame planes, six output
formats and a retained frame after close. The provider remains decode-only.

## Native audio regression tests

After building the native DLL, run the following from the repository root with
Python 3, FFmpeg and FFprobe on `PATH`:

```powershell
python scripts/test_native_audio_reads.py --native-library artifacts/native/win-x64/lsmasnative.dll
```

The tests generate PCM, FLAC, MP3, AAC, Opus, Vorbis and delayed A/V media under
`artifacts`. They verify output lengths using container timing and independent
FFmpeg decoding as appropriate across sub-frame, one-second and longer inputs;
compare full reads with sequential
chunks; check exact lossless random reads and resampler EOF; and truncate only
their temporary media to verify persistent errors and same-handle recovery.
AAC sync fixtures use FFprobe's actual muxed stream starts and preserve the
existing default-PNS decoding cases separately from exact PCM comparisons.
Fresh AAC/Opus middle and near-EOF reads cover default and resampled output;
the PNS-disabled AAC controls require exact PCM. A fixed 48 kHz MOV fixture covers
a positive audio start at sample 10464 and a 48-sample final AAC packet. FFmpeg
`f6a36c7cf` muxed a 0.513-second sine with a 240 ms input offset and AAC PNS
disabled. Newer muxers can round that packet to a full frame.
The complete test process has a 90 second timeout. Use `--native-library` to select another
build and `--artifacts-dir` to choose a different output directory.

## License

This repository is licensed as `GPL-3.0-or-later`. See `LICENSE` and `THIRD_PARTY_NOTICES.md`.
