"""Check native output timestamps on MPEG-2 pictures with late repeat flags."""

import argparse
import ctypes as c
import json
import pathlib
import re
import subprocess
import tempfile
import unittest
from contextlib import contextmanager


SOURCE_FRAMES = 300
SOURCE_FRAME_RATE = "30000/1001"
SOURCE_PTS = [i * 1001 // 30 + (1500 if i >= 120 else 0) for i in range(SOURCE_FRAMES)]


class VideoOptions(c.Structure):
    _fields_ = [
        ("stream_index", c.c_int32), ("threads", c.c_int32), ("seek_mode", c.c_int32),
        ("seek_threshold", c.c_int32), ("direct_rendering", c.c_int32), ("fpsnum", c.c_int32),
        ("fpsden", c.c_int32), ("variable_info", c.c_int32), ("output_format", c.c_char_p),
        ("decoder", c.c_char_p), ("prefer_hw", c.c_int32), ("ff_loglevel", c.c_int32),
        ("cache_index", c.c_int32), ("cachefile", c.c_char_p), ("cachedir", c.c_char_p),
        ("soft_reset", c.c_int32), ("framelist", c.c_int32), ("repeat", c.c_int32), ("dominance", c.c_int32),
    ]


class VideoInfo(c.Structure):
    _fields_ = [(name, c.c_int32) for name in ("width", "height", "num_frames", "fps_num", "fps_den")]


class NativeRepeatPtsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = c.CDLL(str(ARGS.native_library.resolve()))
        handle, error = c.c_void_p, c.POINTER(c.c_void_p)
        for name, result, arguments in (
            ("lsmas_video_open_utf8", handle, [c.c_char_p, c.POINTER(VideoOptions), error]),
            ("lsmas_av_open_utf8", handle, [c.c_char_p, c.POINTER(VideoOptions), c.c_void_p, error]),
            ("lsmas_video_close", None, [handle]),
            ("lsmas_av_close", None, [handle]),
            ("lsmas_audio_get_samples", c.c_int64, [handle, c.c_void_p, c.c_int64, c.c_int64, error]),
            ("lsmas_get_versions_json_utf8", handle, [error]),
            ("lsmas_video_get_info", c.c_int, [handle, c.POINTER(VideoInfo), error]),
            ("lsmas_video_seek_frame", c.c_int, [handle, c.c_int32, error]),
            ("lsmas_video_get_frame_pts", c.c_int64, [handle, c.c_int32, error]),
            ("lsmas_video_get_pts_list", c.c_int32, [handle, c.POINTER(c.c_int64), c.c_int32, error]),
            ("lsmas_free", None, [c.c_void_p]),
        ):
            function = getattr(cls.native, name)
            function.restype, function.argtypes = result, arguments

        # Low-delay MPEG-2 gives each picture identical PTS and DTS in the source.
        cls.mpeg2 = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=s=32x32:r={SOURCE_FRAME_RATE}",
            "-frames:v", str(SOURCE_FRAMES), "-c:v", "mpeg2video", "-flags", "+low_delay", "-bf", "0", "-threads", "1",
            "-f", "mpeg2video", "pipe:1",
        ], timeout=15)
        # In a picture coding extension (ID 8), byte 7 contains the field flags.
        cls.picture_flags = [m.start() + 7 for m in re.finditer(rb"\x00\x00\x01\xb5[\x80-\x8f]", cls.mpeg2)]
        if len(cls.picture_flags) != SOURCE_FRAMES:
            raise ValueError("Expected one MPEG-2 picture coding extension per source frame")

    def call(self, function, *arguments):
        error = c.c_void_p()
        result = function(*arguments, c.byref(error))
        if error:
            message = c.string_at(error).decode("utf-8", errors="replace")
            self.native.lsmas_free(error)
            raise RuntimeError(message)
        return result

    def read_pts(self, stream, expected_count):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "repeat.mkv"
            # setts needs millisecond ticks for the 1.5 s gap that distinguishes source PTS from output CFR.
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "mpegvideo", "-framerate", SOURCE_FRAME_RATE, "-i", "pipe:0",
                "-c:v", "copy", "-time_base:v", "1/1000", "-bsf:v", r"setts=ts=floor(N*1001/30)+1500*gte(N\,120)",
                str(path),
            ], input=stream, check=True, timeout=15)
            probe = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                "stream=time_base,avg_frame_rate:packet=pts", "-of", "json", str(path),
            ], timeout=15))
            video = probe["streams"][0]
            self.assertEqual("1/1000", video["time_base"], "Unexpected fixture time base")
            self.assertEqual(SOURCE_FRAME_RATE, video["avg_frame_rate"], "Unexpected fixture frame rate")
            self.assertEqual(SOURCE_PTS, [packet["pts"] for packet in probe["packets"]], "Unexpected fixture PTS")
            # Default video options enable repeat control and leave the frame rate unforced.
            handle = self.call(self.native.lsmas_video_open_utf8, str(path).encode("utf-8"), None)
            self.assertTrue(handle)
            try:
                get_list = self.native.lsmas_video_get_pts_list
                self.assertEqual(expected_count, self.call(get_list, handle, None, 0))
                prefix = (c.c_int64 * 121)()
                self.assertEqual(len(prefix), self.call(get_list, handle, prefix, len(prefix)))
                single = [self.call(self.native.lsmas_video_get_frame_pts, handle, i) for i in range(expected_count)]
                bulk = (c.c_int64 * expected_count)()
                self.assertEqual(expected_count, self.call(get_list, handle, bulk, expected_count))
                self.assertEqual(single, list(bulk))
                self.assertEqual(single[:len(prefix)], list(prefix))
                return single
            finally:
                self.native.lsmas_video_close(handle)

    def repeated_pictures(self, count):
        # Stop before the next picture so muxing can continue to the end of the audio.
        end = self.mpeg2.index(b"\x00\x00\x01\x00", self.picture_flags[count - 1])
        stream = bytearray(self.mpeg2[:end])
        for offset in self.picture_flags[:count]:
            stream[offset] |= 0x02
        return stream

    def mux_video_and_audio(self, pictures, muxer, *options):
        return subprocess.check_output([
            "ffmpeg", "-v", "error", "-fflags", "+genpts", "-r", SOURCE_FRAME_RATE, "-f", "mpegvideo", "-i", "pipe:0",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.25", "-map", "0:v", "-map", "1:a", "-c:v", "copy",
            "-c:a", "flac" if muxer == "matroska" else "mp2", *options, "-f", muxer, "pipe:1",
        ], input=pictures, timeout=15)

    def without_video_timestamps(self, media):
        stream = bytearray(media)
        # Replace the MPEG-2 video PES optional headers with stuffing of the same length.
        packets = [m.start() for m in re.finditer(b"\x00\x00\x01\xe0", stream)]
        self.assertTrue(any(stream[start + 7] & 0x80 for start in packets))
        for start in packets:
            stream[start + 7] = 0
            length = stream[start + 8]
            stream[start + 9:start + 9 + length] = b"\xff" * length
        return stream

    @contextmanager
    def open_video(self, path, with_audio, repeat=1, fps=25):
        options = VideoOptions(stream_index=-1, threads=1, seek_threshold=10, fpsnum=fps, fpsden=1, repeat=repeat)
        name = str(path).encode("utf-8")
        if with_audio:
            handle = self.call(self.native.lsmas_av_open_utf8, name, c.byref(options), None)
            close = self.native.lsmas_av_close
        else:
            handle = self.call(self.native.lsmas_video_open_utf8, name, c.byref(options))
            close = self.native.lsmas_video_close
        self.assertTrue(handle)
        try:
            info = VideoInfo()
            self.assertEqual(0, self.call(self.native.lsmas_video_get_info, handle, c.byref(info)))
            yield handle, info
        finally:
            close(handle)

    def test_forced_fps_on_a_single_timestamped_picture(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "single.mkv"
            path.write_bytes(self.mux_video_and_audio(self.repeated_pictures(1), "matroska", "-live", "1"))
            probe = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "format=format_name:packet=pts",
                "-of", "json", str(path),
            ], timeout=15))
            self.assertIn("matroska", probe["format"]["format_name"].split(","))
            self.assertEqual(1, len(probe["packets"]))
            pts = probe["packets"][0]["pts"]
            for with_audio in (False, True):
                with self.subTest(with_audio=with_audio), self.open_video(path, with_audio) as (handle, info):
                    self.assertEqual((1, 30000, 1001), (info.num_frames, info.fps_num, info.fps_den))
                    self.assertEqual(pts, self.call(self.native.lsmas_video_get_frame_pts, handle, 0))
                    if with_audio:
                        sample = c.c_float()  # The fixture has one mono audio stream.
                        self.assertEqual(1, self.call(self.native.lsmas_audio_get_samples, handle, c.byref(sample), 128, 1))

    def test_forced_fps_and_best_effort_on_transport_streams(self):
        with tempfile.TemporaryDirectory() as temp:
            timed = pathlib.Path(temp) / "timed.ts"
            untimed = pathlib.Path(temp) / "untimed.ts"
            stream = self.mux_video_and_audio(self.repeated_pictures(8), "mpegts")
            timed.write_bytes(stream)
            untimed.write_bytes(self.without_video_timestamps(stream))
            for with_audio in (False, True):
                with self.subTest(with_audio=with_audio):
                    with self.open_video(timed, with_audio) as (_, info):
                        self.assertEqual((25, 1), (info.fps_num, info.fps_den))
                        self.assertGreater(info.num_frames, 0)
                    with self.open_video(untimed, with_audio, repeat=2) as (_, info):
                        self.assertEqual((8, 30000, 1001), (info.num_frames, info.fps_num, info.fps_den))
                    with self.assertRaisesRegex(RuntimeError, "repeat requested by input video, but unable to obey"):
                        with self.open_video(untimed, with_audio):
                            self.fail("Strict open accepted missing video timestamps")

    def test_strict_repeat_with_forced_fps(self):
        versions = self.call(self.native.lsmas_get_versions_json_utf8)
        self.assertTrue(versions)
        try:
            ffmpeg_remote = json.loads(c.string_at(versions))["ffmpeg"]["git_url"].removesuffix(".git")
            is_akarin = ffmpeg_remote == "https://github.com/AkarinVS/FFmpeg"
        finally:
            self.native.lsmas_free(versions)

        with tempfile.TemporaryDirectory() as temp:
            pictures = self.repeated_pictures(8)
            program_stream = self.mux_video_and_audio(pictures, "vob")
            # Pin the nominal Matroska rate separately from the duplicate PTS. FFmpeg muxer defaults vary.
            duplicate_pts = self.mux_video_and_audio(pictures, "matroska", "-live", "1", "-r:v", "55/2",
                                                     "-bsf:v", "setts=ts=0:time_base=1/1000")
            # Outputs of Akarin's LWLibavSource on the same fixtures with repeat=1 and fpsnum=25.
            for name, data, repeated_count, akarin_output in (
                ("single.m2v", self.repeated_pictures(1), 2, (1, 30000, 1001)),
                ("raw.m2v", pictures, 16, (13, 25, 1)),
                ("untimed.mpg", self.without_video_timestamps(program_stream), 16, None),
                ("duplicate.mkv", duplicate_pts, 16, (8, 55, 2)),
            ):
                path = pathlib.Path(temp) / name
                path.write_bytes(data)
                for with_audio in (False, True):
                    with self.subTest(fixture=name, with_audio=with_audio):
                        with self.open_video(path, with_audio, fps=0) as (_, info):
                            self.assertEqual(repeated_count, info.num_frames)
                        if is_akarin and akarin_output is not None:
                            with self.open_video(path, with_audio) as (handle, info):
                                self.assertEqual(akarin_output, (info.num_frames, info.fps_num, info.fps_den))
                                for i in range(info.num_frames):
                                    self.assertEqual(0, self.call(self.native.lsmas_video_seek_frame, handle, i))
                        else:
                            with self.assertRaisesRegex(RuntimeError, "repeat requested by input video, but unable to obey"):
                                with self.open_video(path, with_audio) as (_, info):
                                    self.fail(f"Strict 25 fps open returned {info.num_frames} frames at {info.fps_num}/{info.fps_den} fps")

    def test_late_duplicate_selects_output_cadence_for_the_whole_clip(self):
        for first_repeat in (260, SOURCE_FRAMES - 1):
            with self.subTest(first_repeat=first_repeat):
                stream = bytearray(self.mpeg2)
                for offset in self.picture_flags[first_repeat:]:
                    stream[offset] |= 0x02  # repeat_first_field doubles a progressive picture
                pts = self.read_pts(stream, SOURCE_FRAMES + (SOURCE_FRAMES - first_repeat))
                # At 30000/1001 fps each output frame spans 1001/30 milliseconds.
                for i, actual in enumerate(pts):
                    self.assertEqual((i * 1001 + 15) // 30, actual, f"output frame {i}")

    def test_no_repeats_preserve_source_pts(self):
        self.assertEqual(SOURCE_PTS, self.read_pts(self.mpeg2, SOURCE_FRAMES))

    def test_repeated_fields_preserve_mapped_source_pts(self):
        # Repeating opposite fields produces three distinct (top, bottom) pairs
        # with source indices (260, 260), (261, 260), and (261, 261).
        stream = bytearray(self.mpeg2)
        for extension in re.finditer(rb"\x00\x00\x01\xb5[\x10-\x1f]", stream):
            stream[extension.start() + 5] &= ~0x08  # clear progressive_sequence
        stream[self.picture_flags[260]] |= 0x02  # repeat bottom field
        stream[self.picture_flags[261]] |= 0x82  # top_field_first and repeat_first_field
        expected = SOURCE_PTS[:262] + [SOURCE_PTS[261]] + SOURCE_PTS[262:]
        self.assertEqual(expected, self.read_pts(stream, SOURCE_FRAMES + 1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-library", type=pathlib.Path, required=True)
    ARGS = parser.parse_args()
    unittest.main(argv=[__file__], verbosity=2)
