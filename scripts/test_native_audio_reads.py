"""Exercise native audio reads with generated media and a bounded child process."""

import argparse
import ctypes as c
import pathlib
import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from contextlib import contextmanager
from fractions import Fraction


Progress = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_char_p, c.c_int32)


class Options(c.Structure):
    _fields_ = [
        ("stream_index", c.c_int32), ("threads", c.c_int32),
        ("av_sync", c.c_int32), ("ff_loglevel", c.c_int32),
        ("decoder", c.c_char_p), ("cache_index", c.c_int32),
        ("cachefile", c.c_char_p), ("cachedir", c.c_char_p),
        ("channel_layout", c.c_uint64), ("sample_rate", c.c_int32),
        ("sample_format", c.c_int32),
    ]


class AudioInfo(c.Structure):
    _fields_ = [
        ("stream_index", c.c_int32), ("sample_rate", c.c_int32),
        ("channels", c.c_int32), ("channel_layout", c.c_uint64),
        ("sample_format", c.c_int32), ("bits_per_sample", c.c_int32),
        ("bytes_per_sample", c.c_int32), ("block_align", c.c_int32),
        ("decoded_samples", c.c_int64), ("delay_samples", c.c_int64),
        ("total_samples", c.c_int64),
    ]


class NativeAudioReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = c.CDLL(str(ARGS.native_library.resolve()))
        cls.native.lsmas_get_versions_json_utf8.argtypes = [c.POINTER(c.c_void_p)]
        cls.native.lsmas_get_versions_json_utf8.restype = c.c_void_p
        cls.native.lsmas_audio_open_utf8.argtypes = [c.c_char_p, c.POINTER(Options), c.POINTER(c.c_void_p)]
        cls.native.lsmas_audio_open_utf8.restype = c.c_void_p
        cls.native.lsmas_audio_get_info.argtypes = [c.c_void_p, c.POINTER(AudioInfo), c.POINTER(c.c_void_p)]
        cls.native.lsmas_audio_get_info.restype = c.c_int
        cls.native.lsmas_audio_get_samples.argtypes = [c.c_void_p, c.c_void_p, c.c_int64, c.c_int64, c.POINTER(c.c_void_p)]
        cls.native.lsmas_audio_get_samples.restype = c.c_int64
        cls.native.lsmas_audio_close.argtypes = [c.c_void_p]
        cls.native.lsmas_av_open_with_progress_utf8.argtypes = [
            c.c_char_p, c.c_void_p, c.POINTER(Options), Progress, c.c_void_p, c.POINTER(c.c_void_p)
        ]
        cls.native.lsmas_av_open_with_progress_utf8.restype = c.c_void_p
        cls.native.lsmas_av_close.argtypes = [c.c_void_p]
        cls.native.lsmas_av_close.restype = None
        cls.native.lsmas_video_get_frame.argtypes = [
            c.c_void_p, c.c_int32, c.c_int, c.POINTER(c.c_uint8), c.c_int32, c.c_void_p, c.POINTER(c.c_void_p)
        ]
        cls.native.lsmas_video_get_frame.restype = c.c_int64
        cls.native.lsmas_free.argtypes = [c.c_void_p]
        cls.temp = tempfile.TemporaryDirectory(prefix="native-audio-", dir=ARGS.artifacts_dir)
        cls.directory = pathlib.Path(cls.temp.name)
        cls.source = cls.directory / "source.wav"
        cls.frames = 48000 * 90
        with wave.open(str(cls.source), "wb") as media:
            media.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            chunk = struct.pack("<1024h", *[cls.sample(i) for i in range(1024)])
            media.writeframes((chunk * ((cls.frames + 1023) // 1024))[:cls.frames * 2])

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @staticmethod
    def sample(index):
        return 1000 + index % 1024

    def error_text(self, error):
        if not error:
            return None
        text = c.string_at(error).decode("utf-8")
        self.native.lsmas_free(error)
        return text

    @contextmanager
    def opened(self, path, av_sync=1, sample_rate=0, expected_format=(48000, 1, 2), cachefile=None):
        options = Options(stream_index=-1, threads=1, av_sync=av_sync,
                          ff_loglevel=-8, cache_index=int(cachefile is not None),
                          cachefile=str(cachefile.resolve()).encode() if cachefile else None,
                          sample_format=1, sample_rate=sample_rate)
        error = c.c_void_p()
        handle = self.native.lsmas_audio_open_utf8(str(path.resolve()).encode("utf-8"), c.byref(options), c.byref(error))
        self.assertTrue(handle, self.error_text(error))
        try:
            info = AudioInfo()
            result = self.native.lsmas_audio_get_info(handle, c.byref(info), c.byref(error))
            self.assertEqual(0, result, self.error_text(error))
            self.assertEqual(expected_format, (info.sample_rate, info.channels, info.bytes_per_sample))
            yield handle, info
        finally:
            self.native.lsmas_audio_close(handle)

    def read(self, handle, start, count, channels=1):
        buffer = (c.c_int16 * max(1, count * channels))(*([-23456] * max(1, count * channels)))
        error = c.c_void_p()
        result = self.native.lsmas_audio_get_samples(handle, buffer, start, count, c.byref(error))
        return result, list(buffer)[:count * channels], self.error_text(error)

    def assert_read(self, handle, info, start, count):
        result, actual, error = self.read(handle, start, count)
        expected = [self.sample(i - info.delay_samples)
                    if 0 <= i < info.total_samples and i >= info.delay_samples else 0
                    for i in range(start, start + count)]
        self.assertEqual(count, result, error)
        self.assertIsNone(error)
        self.assertEqual(expected, actual)

    def versions(self):
        error = c.c_void_p()
        value = self.native.lsmas_get_versions_json_utf8(c.byref(error))
        self.assertTrue(value, self.error_text(error))
        try:
            return json.loads(c.string_at(value))
        finally:
            self.native.lsmas_free(value)

    def test_api_version_metadata_matches_the_exported_abi(self):
        version = self.native.lsmas_get_api_version()
        self.assertEqual(0x010100, version)
        info = self.versions()["lsmasnative"]
        self.assertEqual(version, info["api_version"])
        self.assertEqual(f"{version >> 16}.{(version >> 8) & 255}.{version & 255}", info["api_version_string"])

    def test_random_and_sequential_reads_match_source(self):
        with self.opened(self.source) as (handle, info):
            self.assertEqual(self.frames, info.total_samples)
            self.assertEqual(0, info.delay_samples)
            for start, count in [(0, 0), (0, 1), (1, 1023), (1024, 4096),
                                 (40 * 48000, 8192), (48000, 4096), (48000 + 4096, 4096)]:
                with self.subTest(start=start, count=count):
                    self.assert_read(handle, info, start, count)

    def test_timeline_boundary_padding_remains_successful(self):
        with self.opened(self.source) as (handle, info):
            for start, count in [(-32, 16), (-16, 32), (info.total_samples - 16, 32),
                                 (info.total_samples, 32), (info.total_samples + 1, 32), (0, 32)]:
                with self.subTest(start=start):
                    self.assert_read(handle, info, start, count)

    def make_delayed_media(self, name, video_delay, audio_delay):
        output = self.directory / name
        subprocess.run([
            ARGS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-itsoffset", str(video_delay), "-f", "lavfi", "-i", "color=s=16x16:r=25:d=2",
            "-itsoffset", str(audio_delay), "-i", str(self.source),
            "-map", "0:v", "-map", "1:a", "-c:v", "ffv1", "-c:a", "pcm_s16le",
            "-t", "2", str(output),
        ], check=True, timeout=30)
        return output

    @contextmanager
    def opened_combined(self, path, audio_track, av_sync, *, cached):
        calls = []

        @Progress
        def progress(_, message, percent):
            calls.append(percent)
            return int(cached)

        options = Options(stream_index=audio_track, threads=1, av_sync=av_sync, ff_loglevel=-8,
                          cache_index=1, sample_format=1)
        error = c.c_void_p()
        handle = self.native.lsmas_av_open_with_progress_utf8(
            str(path).encode(), None, c.byref(options), progress, None, c.byref(error))
        self.assertTrue(handle, f"{self.error_text(error)} ({len(calls)} indexing callbacks)")
        try:
            if cached:
                self.assertEqual([], calls)
            else:
                self.assertTrue(calls)
            yield handle
        finally:
            self.native.lsmas_av_close(handle)

    def test_combined_open_reuses_index_with_either_av_sync_setting(self):
        media = self.make_delayed_media("combined-cache.mkv", 0, 0.24).resolve()
        index = media.with_suffix(media.suffix + ".lwi")
        # The fixture has 16x16 black YUV420P frames and starts audio at sample 11520.
        black = bytes([16]) * (16 * 16) + bytes([128]) * (2 * 8 * 8)
        original_index = None
        for path, av_sync, audio_track in [(media, 0, -1), (media, 1, -1), (index, 0, 1),
                                           (index, 1, -1), (index, 0, -1), (media, 0, -1)]:
            cached = original_index is not None
            with self.subTest(path=path.name, cached=cached, av_sync=av_sync, audio_track=audio_track):
                with self.opened_combined(path, audio_track, av_sync, cached=cached) as handle:
                    start = 12000
                    delay = 11520 if av_sync else 0
                    self.assertEqual([self.sample(i - delay) for i in range(start, start + 32)],
                                     self.checked_samples(handle, start, 32))
                    error = c.c_void_p()
                    get_frame = self.native.lsmas_video_get_frame
                    size = get_frame(handle, 10, 0, None, 0, None, c.byref(error))
                    self.assertEqual(len(black), size, self.error_text(error))
                    pixels = (c.c_uint8 * size)()
                    written = get_frame(handle, 10, 0, pixels, 0, None, c.byref(error))
                    self.assertEqual(size, written, self.error_text(error))
                    self.assertEqual(black, bytes(pixels))
                snapshot = index.read_bytes(), index.stat().st_mtime_ns
                if cached:
                    self.assertEqual(original_index, snapshot)
                else:
                    original_index = snapshot

    def test_hoe_direct_index_selects_default_audio_on_multitrack_media(self):
        ffmpeg_repo = self.versions()["ffmpeg"]["git_url"].removesuffix(".git")
        if ffmpeg_repo == "https://github.com/AkarinVS/FFmpeg":
            self.skipTest("H-O index header and combined audio selection")
        media = (self.directory / "two-tracks.mkv").resolve()
        subprocess.run([ARGS.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=s=16x16:r=25:d=1",
                        "-f", "lavfi", "-i", "anullsrc=r=96000:cl=mono", "-i", str(self.source),
                        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-disposition:a:0", "0",
                        "-disposition:a:1", "default", "-c:v", "ffv1", "-c:a", "pcm_s16le", "-t", "1",
                        str(media)], check=True, timeout=30)
        index = media.with_suffix(media.suffix + ".lwi")
        default = b"<DefaultAudioStreamIndex>+0000000002</DefaultAudioStreamIndex>"
        unknown = b"<DefaultAudioStreamIndex>-0000000001</DefaultAudioStreamIndex>"
        expected = [self.sample(i) for i in range(32)]
        for requested in (-1, 1):
            active = 2 if requested == -1 else 1
            with self.opened_combined(media, requested, 1, cached=False) as handle:
                self.assertEqual(expected if active == 2 else [0] * 32, self.checked_samples(handle, 0, 32))
            contents = index.read_bytes()
            header = contents.partition(b"<StreamInfo=")[0].splitlines()
            with self.subTest(requested=requested, header="fresh"):
                self.assertIn(f"<ActiveAudioStreamIndex>{active:+011d}</ActiveAudioStreamIndex>".encode(), header)
                self.assertIn(default, header)
            # A direct open must resolve the media path recorded inside a separately named index.
            direct = index.rename(self.directory / f"tracks-{requested}.lwi")
            for legacy in (False, True):
                with self.subTest(requested=requested, legacy=legacy):
                    if legacy:
                        direct.write_bytes(contents.replace(default, unknown, 1))
                    snapshot = direct.read_bytes(), direct.stat().st_mtime_ns
                    with self.opened_combined(direct, -1, 1, cached=True) as handle:
                        info = AudioInfo()
                        error = c.c_void_p()
                        self.assertEqual(0, self.native.lsmas_audio_get_info(handle, c.byref(info), c.byref(error)),
                                         self.error_text(error))
                        self.assertEqual(2, info.stream_index)
                        self.assertEqual(expected, self.checked_samples(handle, 0, 32))
                    self.assertEqual(snapshot, (direct.read_bytes(), direct.stat().st_mtime_ns))

    def test_positive_delay_padding_and_crossing_reads(self):
        media = self.make_delayed_media("positive-delay.mkv", 0, 0.24)
        with self.opened(media) as (handle, info):
            self.assertEqual(11520, info.delay_samples)
            self.assertEqual(info.decoded_samples + info.delay_samples, info.total_samples)
            for start, count in [(0, 32), (info.delay_samples - 32, 32),
                                 (info.delay_samples - 16, 64), (info.delay_samples + 48, 32),
                                 (info.total_samples - 16, 32)]:
                with self.subTest(start=start):
                    self.assert_read(handle, info, start, count)
        with self.opened(media, av_sync=0) as (handle, info):
            self.assertEqual(0, info.delay_samples)
            self.assert_read(handle, info, 0, 64)

    def test_negative_delay_trims_source_without_short_reads(self):
        media = self.make_delayed_media("negative-delay.mkv", 0.24, 0)
        with self.opened(media) as (handle, info):
            self.assertEqual(-11520, info.delay_samples)
            self.assertEqual(info.decoded_samples + info.delay_samples, info.total_samples)
            for start, count in [(-16, 32), (0, 64), (64, 32), (info.total_samples - 16, 32)]:
                with self.subTest(start=start):
                    self.assert_read(handle, info, start, count)

    def test_valid_silence_is_successful(self):
        media_path = self.directory / "silence.wav"
        with wave.open(str(media_path), "wb") as media:
            media.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            media.writeframes(bytes(48000 * 2))
        with self.opened(media_path) as (handle, _):
            result, actual, error = self.read(handle, 16000, 4096)
            self.assertEqual(4096, result, error)
            self.assertIsNone(error)
            self.assertEqual([0] * 4096, actual)

    def test_truncated_in_range_read_fails_on_each_attempt(self):
        media = self.directory / "truncated.wav"
        shutil.copyfile(self.source, media)
        with self.opened(media) as (handle, info):
            self.assert_read(handle, info, 0, 1024)
            with media.open("r+b") as stream:
                stream.truncate(44 + 2048)
            for attempt in range(2):
                with self.subTest(attempt=attempt):
                    result, _, error = self.read(handle, 40 * 48000, 4096)
                    self.assertEqual(-1, result)
                    self.assertTrue(error, "A failed native read must explain the failure")

    def test_partial_read_with_leading_padding_fails_whole_request(self):
        media = self.directory / "partial.wav"
        shutil.copyfile(self.source, media)
        with self.opened(media) as (handle, info):
            with media.open("r+b") as stream:
                stream.truncate(44 + 2048)
            result, _, error = self.read(handle, -128, info.total_samples + 256)
            self.assertEqual(-1, result)
            self.assertTrue(error, "Leading padding and decoded prefixes must not hide a short read")

    def test_full_retry_recovers_after_source_is_restored(self):
        media = self.directory / "restored.wav"
        shutil.copyfile(self.source, media)
        with self.opened(media) as (handle, info):
            with media.open("r+b") as stream:
                stream.truncate(44 + 2048)
            start = 40 * 48000
            result, _, error = self.read(handle, start, 4096)
            self.assertEqual(-1, result)
            self.assertTrue(error)
            with self.source.open("rb") as source, media.open("r+b") as destination:
                shutil.copyfileobj(source, destination)
            self.assert_read(handle, info, start, 4096)
            self.assert_read(handle, info, start + 4096, 4096)

    def assert_samples_equal(self, expected, actual):
        self.assertEqual(len(expected), len(actual))
        mismatch = next((i for i, (left, right) in enumerate(zip(expected, actual)) if left != right), None)
        if mismatch is not None:
            self.fail(f"PCM sample {mismatch}: expected {expected[mismatch]}, got {actual[mismatch]}")

    def generated_codec_media(self, codec, extension, duration):
        path = self.directory / f"{codec}-{duration}.{extension}"
        subprocess.run([
            ARGS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"sine=frequency=997:sample_rate=44100:duration={duration}",
            "-ac", "2", "-c:a", codec,
            *(["-aac_pns", "0"] if codec == "aac" else []), str(path),
        ], check=True, timeout=10)
        return path

    def audio_stream(self, media):
        result = subprocess.run([
            ARGS.ffprobe, "-v", "error", "-select_streams", "a:0", "-show_streams",
            "-of", "json", str(media),
        ], check=True, capture_output=True, timeout=10)
        return json.loads(result.stdout)["streams"][0]

    def valid_codec_frames(self, media, codec, duration, native_rate):
        if codec in ("aac", "libopus"):
            stream = self.audio_stream(media)
            frames = round(Fraction(stream["duration_ts"]) * Fraction(stream["time_base"]) * native_rate)
            if codec == "libopus":
                data = media.read_bytes()
                header = data.index(b"OpusHead")
                # Ogg's final granule includes the initial Opus pre-skip.
                frames -= struct.unpack_from("<H", data, header + 10)[0]
            return frames
        # The generated PCM length, and MP3's gapless length, are independent
        # of how an installed FFmpeg decoder handles a final partial AAC packet.
        return round(Fraction(duration) * 44100)

    def checked_samples(self, handle, start, count, channels=1):
        result, samples, error = self.read(handle, start, count, channels)
        self.assertEqual(count, result, error)
        self.assertIsNone(error)
        self.assertNotIn(-23456, samples, "A low-amplitude fixture must overwrite every output sample")
        return samples

    def assert_signal_preserved(self, expected, actual, sample_rate, channels=1):
        self.assertEqual(len(expected), len(actual))
        frames = len(expected) // channels
        window = math.ceil(Fraction(2 * sample_rate, 997))
        for offset in range(0, frames, window):
            # Anchor the last window at EOF: a valid prefix must not hide a
            # decoder shortfall replaced by a silent suffix. Respect genuine
            # padding whenever the full decode has no signal in that window.
            start = min(offset, max(0, frames - window))
            end = min(start + window, frames)
            for channel in range(channels):
                reference = expected[start * channels + channel:end * channels:channels]
                samples = actual[start * channels + channel:end * channels:channels]
                with self.subTest(window_start=start, channel=channel):
                    if any(value > 0 for value in reference):
                        self.assertTrue(any(value > 0 for value in samples), "Positive tone samples were lost")
                    if any(value < 0 for value in reference):
                        self.assertTrue(any(value < 0 for value in samples), "Negative tone samples were lost")

    def ffmpeg_samples(self, media, sample_rate, internal_float=False, *, input_args=(), filters=()):
        filters = list(filters)
        if internal_float:
            filters.append(f"aresample={sample_rate}:internal_sample_fmt=fltp")
        result = subprocess.run([
            ARGS.ffmpeg, "-hide_banner", "-loglevel", "error", *input_args, "-i", str(media),
            *(["-af", ",".join(filters)] if filters else []),
            "-ar", str(sample_rate), "-c:a", "pcm_s16le", "-f", "s16le", "-",
        ], check=True, capture_output=True, timeout=10)
        self.assertEqual(b"", result.stderr)
        return list(struct.unpack(f"<{len(result.stdout) // 2}h", result.stdout))

    def test_valid_codecs_and_resampled_eof_match_real_output_length(self):
        for codec, extension, native_rate in [
            ("pcm_s16le", "wav", 44100), ("flac", "flac", 44100),
            ("libmp3lame", "mp3", 44100), ("aac", "m4a", 44100),
            ("libopus", "opus", 48000),
        ]:
            for duration in ("0.003", "1.013", "3.117"):
                media = self.generated_codec_media(codec, extension, duration)
                for rate in dict.fromkeys((native_rate, 32000, 48000)):
                    with self.subTest(codec=codec, duration=duration, rate=rate):
                        native_frames = self.valid_codec_frames(media, codec, duration, native_rate)
                        count = math.ceil(Fraction(native_frames * rate, native_rate))
                        with self.opened(media, sample_rate=rate, expected_format=(rate, 2, 2)) as (handle, info):
                            self.assertEqual(count, info.total_samples)
                            self.assertEqual(count, info.decoded_samples)
                            self.assertEqual(0, info.delay_samples)
                            result, whole, error = self.read(handle, 0, count, 2)
                            self.assertEqual(count, result, error)
                            self.assertIsNone(error)
                            self.assertNotEqual([0] * len(whole), whole)
                            # Check each EOF edge, a singleton and a backwards seek.
                            for start, length in [(count - 1, 1), (max(0, count - 137), min(count, 137)),
                                                  (0, min(count, 57)), (count // 2, min(64, count - count // 2)),
                                                  (count, 17), (-13, min(26, count + 13))]:
                                got, samples, error = self.read(handle, start, length, 2)
                                self.assertEqual(length, got, error)
                                self.assertIsNone(error)
                                if start >= count:
                                    self.assertEqual([0] * (length * 2), samples)
                                if start < 0:
                                    self.assertEqual([0] * (-start * 2), samples[: -start * 2])
                        # A new handle follows the same full decode order. This
                        # tests chunk boundaries without imposing bit-exact lossy
                        # random access on decoder synthesis/PNS state.
                        with self.opened(media, sample_rate=rate, expected_format=(rate, 2, 2)) as (handle, _):
                            sequential = []
                            for start in range(0, count, 4093):
                                length = min(4093, count - start)
                                got, samples, error = self.read(handle, start, length, 2)
                                self.assertEqual(length, got, error)
                                sequential.extend(samples)
                            self.assert_samples_equal(whole, sequential)

    def test_compressed_cached_index_reads_match_independent_decode(self):
        for codec, extension, rate in [("libmp3lame", "mp3", 44100), ("aac", "m4a", 44100), ("libopus", "opus", 48000)]:
            media = self.generated_codec_media(codec, extension, "1.013")
            count = self.valid_codec_frames(media, codec, "1.013", rate)
            index = media.with_suffix(".lwi")
            # Older FFmpeg CLIs emit the whole last AAC frame. Only PCM inside
            # the container's declared range belongs to the reference.
            pcm = self.ffmpeg_samples(media, rate)[:count * 2]
            self.assertEqual(count * 2, len(pcm))
            for cached in (False, True):
                with self.subTest(codec=codec, existing_index=cached):
                    before = index.stat().st_mtime_ns if cached else None
                    with self.opened(media, cachefile=index, expected_format=(rate, 2, 2)) as (handle, info):
                        self.assertEqual((count, 0, count), (info.decoded_samples, info.delay_samples, info.total_samples))
                        for start, length in [(0, count), (count - 137, 160), (count // 2, 173), (-11, 87)]:
                            lo, hi = max(0, start), min(count, start + length)
                            actual = self.checked_samples(handle, start, length, 2)
                            self.assertEqual([0] * (lo - start) * 2, actual[:(lo - start) * 2])
                            self.assertEqual([0] * (start + length - hi) * 2, actual[(hi - start) * 2:])
                            signal = actual[(lo - start) * 2:(hi - start) * 2]
                            expected = pcm[lo * 2:hi * 2]
                            if codec == "libopus" and lo > 0:
                                self.assert_signal_preserved(expected, signal, rate, 2)
                            else:
                                # Independent decoder builds can round S16 conversion differently.
                                self.assertLessEqual(max(abs(a - b) for a, b in zip(expected, signal)), 2)
                    self.assertTrue(index.is_file())
                    if cached:
                        self.assertEqual(before, index.stat().st_mtime_ns)

    def assert_pcm_read(self, handle, pcm, start, length):
        actual = self.checked_samples(handle, start, length)
        expected = pcm[start:start + length]
        # Independent S16 conversions may differ in the last bit.
        self.assertLessEqual(max((abs(a - b) for a, b in zip(actual, expected)), default=0), 1)
        self.assertEqual([0] * (length - len(expected)), actual[len(expected):])

    def encode_opus_bursts(self, media, samples, *encoder_args):
        # Silent preroll makes the bursts comparable after random seeks.
        source = f"aevalsrc=0.15*sin(2*PI*997*t)*not(between(n\\,960\\,{samples - 961})):s=48000"
        subprocess.run([ARGS.ffmpeg, "-v", "error", "-f", "lavfi", "-i", source,
                        "-af", f"atrim=end_sample={samples}", "-c:a", "libopus", *encoder_args, str(media)],
                       check=True, timeout=10)

    def test_opus_tail_duration_uses_stream_time_base(self):
        for ext, ms, count in [("mka", "2.5", 48000), ("mka", "5", 48000),
                               ("opus", "2.5", 48017), ("mp4", "2.5", 48017)]:
            media = self.directory / f"lowdelay-{ms}.{ext}"
            self.encode_opus_bursts(media, count, "-application", "lowdelay", "-frame_duration", ms,
                                    *(["-movie_timescale", "48000"] if ext == "mp4" else []))
            # Some FFmpeg versions decode the last MP4 packet beyond its declared duration.
            filters = [f"atrim=end_sample={count}"] if ext == "mp4" else []
            pcm = self.ffmpeg_samples(media, 48000, filters=filters)
            self.assertEqual(count, len(pcm))
            self.assertTrue(any(pcm[-24:]))
            index = media.with_suffix(media.suffix + ".lwi")
            for cached in (False, True):
                with self.opened(media, cachefile=index) as (handle, info):
                    with self.subTest(media=media.name, cached=cached, check="length"):
                        self.assertEqual((count, 0, count), (info.decoded_samples, info.delay_samples, info.total_samples))
                    for start, length in [(count - 48, 72), (0, count)]:
                        with self.subTest(media=media.name, cached=cached, start=start):
                            self.assert_pcm_read(handle, pcm, start, length)

    def test_matroska_opus_block_padding(self):
        segment = self.directory / "segment.mka"
        splice = 48624
        self.encode_opus_bursts(segment, splice)
        concat = self.directory / "segments.txt"
        concat.write_text("file 'segment.mka'\nfile 'segment.mka'\n", encoding="ascii")
        media = self.directory / "joined.mka"
        subprocess.run([ARGS.ffmpeg, "-v", "error", "-f", "concat", "-i", str(concat), "-c", "copy",
                        "-write_crc32", "0", str(media)], check=True, timeout=10)
        self.check_matroska_opus_block_padding(media, splice)

        # The muxer writes two 500,000 ns DiscardPadding elements (24 samples).
        # Negating the first moves its cut from the end of the block to the beginning.
        element = bytes.fromhex("75 A2 83")  # EBML element ID and three-byte payload size
        trailing = element + (500_000).to_bytes(3, "big", signed=True)
        leading = element + (-500_000).to_bytes(3, "big", signed=True)
        data = media.read_bytes()
        self.assertEqual(2, data.count(trailing))
        signed = self.directory / "leading.mka"
        signed.write_bytes(data.replace(trailing, leading, 1))
        self.check_matroska_opus_block_padding(signed, splice)

    def check_matroska_opus_block_padding(self, media, splice):
        pcm = self.ffmpeg_samples(media, 48000)
        self.assertEqual(97560, len(pcm))
        index = media.with_suffix(".lwi")
        for opening in ("fresh", "reopened", "legacy"):
            if opening == "legacy":
                # Older readers/writers know only the coded Length on each packet line.
                packets, rest = index.read_bytes().split(b"</LibavReaderIndex>", 1)
                lines = [line.split(b",", 1)[0] if line.startswith(b"Length=") else line
                         for line in packets.split(b"\n")]
                index.write_bytes(b"\n".join(lines) + b"</LibavReaderIndex>" + rest)
            before = index.stat().st_mtime_ns if index.exists() else None
            with self.opened(media, cachefile=index) as (handle, info):
                with self.subTest(media=media.name, opening=opening, check="length"):
                    self.assertEqual((len(pcm), 0, len(pcm)), (info.decoded_samples, info.delay_samples, info.total_samples))
                for start, length in [(splice - 48, 48), (splice, 512), (splice + 360, 200),
                                      (splice - 48, 512), (0, len(pcm)), (len(pcm) - 64, 80)]:
                    with self.subTest(media=media.name, opening=opening, start=start, length=length):
                        self.assert_pcm_read(handle, pcm, start, length)
            if before is not None:
                self.assertEqual(before, index.stat().st_mtime_ns)

    def test_ogg_vorbis_reads_match_decoded_windows(self):
        for samples, page_duration in [(48624, None), (48624, 60000), (149616, None),
                                       (1, None), (128, None), (129, None), (144, None), (704, None)]:
            media = self.directory / f"vorbis-{samples}-{page_duration}.ogg"
            subprocess.run([
                ARGS.ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"sine=sample_rate=48000,atrim=end_sample={samples}",
                "-c:a", "libvorbis", *(["-page_duration", str(page_duration)] if page_duration else []), str(media),
            ], check=True, timeout=10)
            for rate in ((48000, 32000) if samples == 48624 else (48000,)):
                index = media.with_suffix(f".{rate}.lwi")
                # Keep any negative-time overlap window out of the PCM. Use the encoder
                # input length before resampling instead of the demuxer's EOS discard.
                pcm = self.ffmpeg_samples(media, rate, internal_float=True,
                                          input_args=("-copyts", "-flags2", "+skip_manual"),
                                          filters=("atrim=start_pts=0", f"atrim=end_sample={samples}"))
                count = len(pcm)
                self.assertEqual(samples * rate // 48000, count)
                tail = min(64, count)
                for cached in (False, True):
                    with self.subTest(samples=samples, page_duration=page_duration, rate=rate, cached=cached):
                        previous_mtime = index.stat().st_mtime_ns if cached else None
                        with self.opened(media, sample_rate=rate, expected_format=(rate, 1, 2), cachefile=index) as (handle, info):
                            self.assertEqual((count, 0, count), (info.decoded_samples, info.delay_samples, info.total_samples))
                            reads = [(count - tail, tail + 19), (0, count), (count - tail, tail),
                                     (count + 1, 17), (count // 2, 73), (0, 32)]
                            if rate == 32000:
                                # The seek preroll lands on a rounded frame boundary, one input sample into the frame.
                                reads.append((1814, 57))
                            for start, length in reads:
                                with self.subTest(start=start, length=length):
                                    self.assert_pcm_read(handle, pcm, start, length)
                        if cached:
                            self.assertEqual(previous_mtime, index.stat().st_mtime_ns)

    def test_ogg_audio_ends_before_video(self):
        # The audio EOS page lies outside the Ogg demuxer's stream duration probe.
        for codec, page_duration, delay in [("libvorbis", 60000, 12000), ("libopus", 60000, 12000),
                                            ("libvorbis", 9000000, 0), ("libopus", 9000000, 0)]:
            media = self.directory / f"early-{codec}-eos-{page_duration}.ogv"
            subprocess.run([
                ARGS.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x128:r=25:d=6",
                "-itsoffset", str(delay / 48000), "-f", "lavfi", "-i", "sine=frequency=997:sample_rate=48000:duration=1.013",
                "-c:v", "libvpx", "-deadline", "realtime", "-b:v", "512k", "-c:a", codec,
                "-page_duration", str(page_duration), str(media),
            ], check=True, timeout=10)
            if codec == "libvorbis" and delay == 0:
                pcm = self.ffmpeg_samples(media, 48000, input_args=("-copyts", "-flags2", "+skip_manual"),
                                          filters=("atrim=start_pts=0", "atrim=end_sample=48624"))
            else:
                pcm = self.ffmpeg_samples(media, 48000)
            self.assertEqual(48624, len(pcm))
            timeline = [0] * delay + pcm
            index = media.with_suffix(".lwi")
            for cached in (False, True):
                with self.subTest(codec=codec, page_duration=page_duration, cached=cached):
                    with self.opened(media, cachefile=index) as (handle, info):
                        self.assertEqual((len(pcm), delay, len(timeline)),
                                         (info.decoded_samples, info.delay_samples, info.total_samples))
                        if codec == "libvorbis":
                            self.assert_pcm_read(handle, timeline, len(timeline) - 64, 83)
                        else:
                            tail = self.checked_samples(handle, len(timeline) - 128, 147)
                            self.assert_signal_preserved(pcm[-128:], tail[:128], 48000)
                            self.assertEqual([0] * 19, tail[128:])
                        self.assert_pcm_read(handle, timeline, 0, len(timeline))

    def test_mpegts_mp2_early_byte_seek_matches_continuous_decode(self):
        # One MP2 frame per TS packet. The first PES has unspecified length, so
        # reading it buffers the second packet (byte 752). Seeking to byte 940
        # from there returns that buffered packet first. Its DTS is 564 ticks,
        # which also happens to be the byte offset of the first packet.
        media = pathlib.Path(__file__).with_name("fixtures") / "mp2-early-seek.ts"
        frame = 1152
        with self.opened(media, av_sync=0) as (handle, info):
            self.assertEqual(12 * frame, info.total_samples)
            reference = self.checked_samples(handle, 0, info.total_samples)

        # Frame 4 makes Akarin seek to packet 3 with one frame of preroll.
        # H-O indexes this stream as MP3 and needs six, so frame 9 does the same.
        for target in (3 * frame + 53, 8 * frame + 53):
            with self.opened(media, av_sync=0) as (handle, _):
                for start, count in [(0, frame), (target, frame), (target + frame, 177),
                                     (frame, frame), (len(reference) - frame, frame), (target, frame)]:
                    with self.subTest(target=target, start=start, count=count):
                        actual = self.checked_samples(handle, start, count)
                        expected = reference[start:start + count]
                        # Resetting fixed-point MP2 synthesis can change the last S16 bit.
                        self.assertLessEqual(max(abs(a - b) for a, b in zip(actual, expected)), 1)

    def test_fresh_aac_and_opus_middle_and_near_eof_reads_recover_to_head(self):
        for codec, extension, native_rate in [("aac", "m4a", 44100), ("libopus", "opus", 48000)]:
            media = self.generated_codec_media(codec, extension, "1.013")
            native_frames = self.valid_codec_frames(media, codec, "1.013", native_rate)
            for requested_rate in (0, 32000, 44100):
                rate = requested_rate or native_rate
                count = math.ceil(Fraction(native_frames * rate, native_rate))
                with self.opened(media, sample_rate=requested_rate, expected_format=(rate, 2, 2)) as (handle, info):
                    self.assertEqual(count, info.total_samples)
                    reference = self.checked_samples(handle, 0, count, 2)
                for start in (count // 2, count - 137):
                    with self.subTest(codec=codec, requested_rate=requested_rate, first_start=start):
                        # Nothing is read on this handle before the first seek.
                        with self.opened(media, sample_rate=requested_rate, expected_format=(rate, 2, 2)) as (handle, info):
                            self.assertEqual(count, info.total_samples)
                            actual = self.checked_samples(handle, start, count - start, 2)
                            if codec == "aac":
                                # PNS is disabled when encoding this fixture;
                                # all requested samples must match, not just its tone.
                                self.assert_samples_equal(reference[start * 2:], actual)
                            else:
                                self.assert_signal_preserved(reference[start * 2:], actual, rate, 2)
                            self.assertEqual([0] * 34, self.checked_samples(handle, count, 17, 2))
                            self.checked_samples(handle, 0, 128, 2)
                            recovered = self.checked_samples(handle, 0, count, 2)
                            self.assert_samples_equal(reference, recovered)
                            tail = self.checked_samples(handle, count - 137, 154, 2)
                            if codec == "aac":
                                self.assert_samples_equal(reference[-274:], tail[:274])
                            else:
                                self.assert_signal_preserved(reference[-274:], tail[:274], rate, 2)
                            self.assertEqual([0] * 34, tail[274:])

    def test_resampled_lossless_random_reads_match_whole_decode(self):
        for codec, extension in [("pcm_s16le", "wav"), ("flac", "flac")]:
            media = self.generated_codec_media(codec, extension, "3.117")
            for rate in (32000, 48000):
                with self.subTest(codec=codec, rate=rate):
                    with self.opened(media, sample_rate=rate, expected_format=(rate, 2, 2)) as (handle, info):
                        result, whole, error = self.read(handle, 0, info.total_samples, 2)
                        self.assertEqual(info.total_samples, result, error)
                        for start, count in [(info.total_samples - 1, 1), (197, 1024),
                                             (info.total_samples - 137, 137), (1, 313), (0, 57)]:
                            result, samples, error = self.read(handle, start, count, 2)
                            self.assertEqual(count, result, error)
                            self.assertEqual(whole[start * 2:(start + count) * 2], samples)
                    for start in (len(whole) // 4, len(whole) // 2 - 137):
                        with self.opened(media, sample_rate=rate, expected_format=(rate, 2, 2)) as (handle, info):
                            samples = self.checked_samples(handle, start, info.total_samples - start, 2)
                            self.assert_samples_equal(whole[start * 2:], samples)

    def test_resampled_truncated_tail_is_not_replaced_by_filter_padding(self):
        media = self.directory / "resampled-truncated.wav"
        shutil.copyfile(self.source, media)
        with self.opened(media, sample_rate=32000, expected_format=(32000, 1, 2)) as (handle, info):
            result, _, error = self.read(handle, 0, 64)
            self.assertEqual(64, result, error)
            with media.open("r+b") as stream:
                stream.truncate(media.stat().st_size - 64)
            for _ in range(2):
                result, _, error = self.read(handle, info.total_samples - 256, 256)
                self.assertEqual(-1, result)
                self.assertTrue(error)
            with self.source.open("rb") as source, media.open("r+b") as destination:
                shutil.copyfileobj(source, destination)
            result, samples, error = self.read(handle, info.total_samples - 256, 256)
            self.assertEqual(256, result, error)
            self.assertIsNone(error)
            self.assertNotEqual([0] * 256, samples)

    def test_aac_priming_is_not_applied_twice_to_video_sync(self):
        for video_delay, audio_delay, partial_tail in [(0, 0, False), (0, 0.24, False),
                                                       (0.24, 0, False), (0, 0.24, True)]:
            with self.subTest(video_delay=video_delay, audio_delay=audio_delay, partial_tail=partial_tail):
                media = self.directory / f"aac-sync-{video_delay}-{audio_delay}-{partial_tail}.mp4"
                if partial_tail:
                    shutil.copyfile(pathlib.Path(__file__).with_name("fixtures") / "aac-positive-partial.mp4", media)
                else:
                    subprocess.run([
                        ARGS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-itsoffset", str(video_delay), "-f", "lavfi", "-i", "color=s=16x16:r=25:d=2",
                        "-itsoffset", str(audio_delay), "-i", str(self.source),
                        "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-fps_mode", "passthrough",
                        "-c:a", "aac", "-aac_pns", "0", "-t", "1.2", str(media),
                    ], check=True, timeout=10)
                metadata = subprocess.run([
                    ARGS.ffprobe, "-v", "error", "-show_streams", "-of", "json", str(media),
                ], check=True, capture_output=True, timeout=10)
                streams = json.loads(metadata.stdout)["streams"]
                starts = {stream["codec_type"]: Fraction(stream["start_pts"]) * Fraction(stream["time_base"])
                          for stream in streams}
                # The muxer's edit list decides the actual starts. In particular,
                # positive AAC offsets may retain the coded priming packet.
                audio = next(stream for stream in streams if stream["codec_type"] == "audio")
                valid_frames = round(Fraction(audio["duration_ts"]) * Fraction(audio["time_base"]) * 48000)
                if partial_tail:
                    self.assertEqual((10464, 25648), (audio["start_pts"], valid_frames))
                for requested_rate in (0, 32000, 44100):
                    rate = requested_rate or 48000
                    expected_delay = math.ceil((starts["audio"] - starts["video"]) * rate)
                    expected_frames = math.ceil(Fraction(valid_frames * rate, 48000))
                    with self.subTest(rate=rate, delay=expected_delay):
                        with self.opened(media, av_sync=0, sample_rate=requested_rate,
                                         expected_format=(rate, 1, 2)) as (handle, unshifted):
                            self.assertEqual(expected_frames, unshifted.total_samples)
                            self.assertEqual(0, unshifted.delay_samples)
                            original = self.checked_samples(handle, 0, unshifted.total_samples)
                        with self.opened(media, sample_rate=requested_rate,
                                         expected_format=(rate, 1, 2)) as (handle, info):
                            self.assertEqual(expected_delay, info.delay_samples)
                            self.assertEqual(expected_frames, info.decoded_samples)
                            self.assertEqual(expected_frames + expected_delay, info.total_samples)
                            # The first full read catches negative-offset priming;
                            # positive MOV reads also exercise the constructor's
                            # tail probe followed by rewind from demuxer EOF.
                            actual = self.checked_samples(handle, 0, info.total_samples)
                            expected = ([0] * expected_delay + original if expected_delay >= 0
                                        else original[-expected_delay:])
                            self.assert_samples_equal(expected, actual)
                            self.assertEqual([0] * 17, self.checked_samples(handle, info.total_samples, 17))
                            self.checked_samples(handle, info.total_samples - 137, 137)
                            self.assert_samples_equal(expected, self.checked_samples(handle, 0, info.total_samples))
                        with self.opened(media, sample_rate=requested_rate,
                                         expected_format=(rate, 1, 2)) as (handle, info):
                            tail = self.checked_samples(handle, info.total_samples - 137, 154)
                            self.assert_signal_preserved(expected[-137:], tail[:137], rate)
                            self.assertEqual([0] * 17, tail[137:])

    def test_internal_timestamp_gap_keeps_existing_contiguous_pcm_timeline(self):
        # Native does not expose AviSynth's fill_agaps option. Its default
        # timeline contains the decoded packets, without adding synthetic silence.
        frames, gap_start, gap_end = 192000, 48 * 1024, 72 * 1024
        source_samples = [1000 + (index * 7) % 2047 for index in range(frames)]
        expected = source_samples[:gap_start] + source_samples[gap_end:]
        source = self.directory / "gap-source.wav"
        compact = self.directory / "gap-compacted.wav"
        for path, samples in [(source, source_samples), (compact, expected)]:
            with wave.open(str(path), "wb") as stream:
                stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                stream.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        media = self.directory / "internal-gap.mkv"
        subprocess.run([
            ARGS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
            "-af", "asetnsamples=n=1024:p=0,aselect=not(between(n\\,48\\,71))",
            "-c:a", "pcm_s16le", str(media),
        ], check=True, timeout=10)
        packet_result = subprocess.run([
            ARGS.ffprobe, "-v", "error", "-show_packets", "-of", "json", str(media),
        ], check=True, capture_output=True, timeout=10)
        packets = json.loads(packet_result.stdout)["packets"]
        gaps = [Fraction(right["pts_time"]) - Fraction(left["pts_time"]) - Fraction(left["duration_time"])
                for left, right in zip(packets, packets[1:])]
        self.assertEqual(1, sum(gap > Fraction(1, 2) for gap in gaps))
        for requested_rate in (0, 32000, 44100):
            rate = requested_rate or 48000
            # PCM-only FFmpeg resampling is independent of MOV edit lists,
            # codec priming, and the compressed decoder under test.
            reference = expected if rate == 48000 else self.ffmpeg_samples(compact, rate, internal_float=True)
            with self.subTest(rate=rate):
                with self.opened(media, av_sync=0, sample_rate=requested_rate,
                                 expected_format=(rate, 1, 2)) as (handle, info):
                    self.assertEqual(len(reference), info.total_samples)
                    self.assertEqual(0, info.delay_samples)
                    whole = self.checked_samples(handle, 0, info.total_samples)
                    self.assert_samples_equal(reference, whole)
                boundary = gap_start * rate // 48000
                for start in (boundary - 128, boundary, boundary + 128):
                    with self.opened(media, av_sync=0, sample_rate=requested_rate,
                                     expected_format=(rate, 1, 2)) as (handle, _):
                        self.assert_samples_equal(reference[start:start + 256], self.checked_samples(handle, start, 256))

    def test_strong_downsampling_counts_and_returns_the_full_eof(self):
        for frames in (264, 192000):
            with self.subTest(frames=frames):
                media = self.directory / f"high-rate-{frames}.wav"
                with wave.open(str(media), "wb") as stream:
                    stream.setparams((1, 2, 192000, 0, "NONE", "not compressed"))
                    stream.writeframes(struct.pack(f"<{frames}h", *([1234] * frames)))
                expected = self.ffmpeg_samples(media, 8000, internal_float=True)
                if not expected:
                    # This sub-filter-width duration legitimately produces no
                    # resampler output; opening must report that empty timeline.
                    options = Options(stream_index=-1, threads=1, av_sync=0, ff_loglevel=-8,
                                      cache_index=0, sample_format=1, sample_rate=8000)
                    error = c.c_void_p()
                    handle = self.native.lsmas_audio_open_utf8(str(media.resolve()).encode(), c.byref(options), c.byref(error))
                    if handle:
                        self.native.lsmas_audio_close(handle)
                    self.assertFalse(handle)
                    self.assertTrue(self.error_text(error))
                else:
                    with self.opened(media, sample_rate=8000, expected_format=(8000, 1, 2)) as (handle, info):
                        self.assertEqual(len(expected), info.total_samples)
                        result, samples, error = self.read(handle, 0, info.total_samples)
                        self.assertEqual(info.total_samples, result, error)
                        self.assert_samples_equal(expected, samples)


def main():
    global ARGS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-library", type=pathlib.Path, required=True)
    parser.add_argument("--artifacts-dir", type=pathlib.Path, default=pathlib.Path("artifacts/native-audio-tests"))
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    ARGS = parser.parse_args()
    ARGS.artifacts_dir.mkdir(parents=True, exist_ok=True)
    if ARGS.child:
        result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(NativeAudioReadTests))
        return 0 if result.wasSuccessful() else 1
    try:
        return subprocess.run([sys.executable, __file__, *sys.argv[1:], "--child"], timeout=90, check=False).returncode
    except subprocess.TimeoutExpired:
        print("Native audio tests exceeded the 90 second total timeout", file=sys.stderr)
        return 124


if __name__ == "__main__":
    sys.exit(main())
