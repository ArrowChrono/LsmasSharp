# LsmasSharp

LsmasSharp is a .NET video/audio provider that ports the `LWLibavSource` and `LWLibavAudioSource` behavior from L-SMASH-Works into a standalone library. It does not require VapourSynth at runtime. The managed NuGet package is native-free; applications load `lsmasnative` explicitly when they need decoding.

The Windows x64 native build uses the Akarin forks of L-SMASH-Works and FFmpeg. The H-O backend, its build instructions and its submodule pins are archived on the `core/hoe` branch.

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
metadata when opening it. For Ogg Vorbis, the first packet after each seek
primes the overlap window. The final page's granule position sets the end
of the decoded PCM.
The native library exposes API 1.1.0.
Use the native release, Git revision and build manifest to identify the audio fixes.

Lossy decoder synthesis state can make independently sought PCM differ from a
continuous decode, notably AAC perceptual noise substitution. This contract
preserves valid sample ranges and reports real failures; it does not promise
bit-identical synthesis across arbitrary decoder seeks.

## Dolby Vision preview with Akarin

For HEVC sources with Dolby Vision metadata, Akarin decodes the base layer and exposes each picture's resolved mapping and display metadata through `lsmas_video_frame_get_dovi_metadata`. Frame requests can arrive in any order. Profile 7 FEL reconstruction is outside this preview path.

A fresh `.lwi` collects in-band RPUs during the regular HEVC packet scan, including the first RPU that appears midstream. With caching enabled, resolved metadata is stored in a separate `.lwi.dovi` companion. When an existing `.lwi` is reused, the container configuration or an RPU in a packet needed for decoding identifies Dolby Vision. The first frame request that needs the metadata can rebuild a missing or invalid companion in one pass. This also works on a direct seek. Ordinary HEVC requires no additional packet reads and produces no companion. The standard index remains compatible with the same Akarin L-SMASH-Works index version.

## Reproducible Akarin Windows x64 builds

Run `python scripts/build_akarin_native.py --release` on Windows or Ubuntu 24.04.
Install the Zig version pinned in `scripts/native_build_common.py`, Python 3.10+,
Git and a tar with zstd support. On Windows the FFmpeg build uses Ubuntu in WSL.
The Windows entry `scripts/build_win64.ps1` also builds the managed solution.

To prepare FFmpeg and link the DLL in separate steps, run these commands from the repository root.

```powershell
$prefix = "build-deps/ffmpeg-akarin"
./scripts/build_ffmpeg_lsmas_win64_local_mingw_static_wsl.ps1 -OutputDir $prefix
./scripts/build_lsmasnative_win64_zig.ps1 -FfmpegPrefix $prefix -Release
```

The WSL entry uses `--ffmpeg-only` to build or reuse a verified prefix under `build-deps/` or
`artifacts/`. Use `-Clean` to force a rebuild and `-Jobs` to set build parallelism. The pinned
recipe replaces the old `-FfmpegRepo`, `-FfmpegRef`, `-LsMashRepo` and `-LsMashRef` options.
Only the second step requires Zig. On Linux, pass `--ffmpeg-only` to the Python build, then run
`bash scripts/build_lsmasnative_win64_zig.sh --ffmpeg-prefix PATH --release` with the same prefix.

The build pins Akarin L-SMASH-Works `024ac718` and FFmpeg `7cb67626`, applies the index
observer and audio patches, and verifies the MSYS2 MinGW64 libdovi 3.4.0-1 package
before static linking. Local dependencies live under `build-deps/`. Use
`--skip-ffmpeg --ffmpeg-prefix PATH` to reuse a built Akarin prefix, or `--lsmas-works-dir PATH`
to read the pinned commit from an existing Git tree. The default output directory,
`artifacts/native/win-x64/`, contains the DLL, PDB, libdovi license and build manifest.
Release builds also place these four files at the root of a ZIP named with the first
16 hex digits of its SHA-256 and print the full digest. Windows packagers can pin that
filename and digest. The manifest records the native revision, patch hashes and DLL SHA-256.
A manual `akarinvs-win64` workflow run makes the same ZIP available as a downloadable artifact.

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
