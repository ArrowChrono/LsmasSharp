"""Check native output timestamps on MPEG-2 pictures with late repeat flags."""

import argparse
import ctypes as c
import pathlib
import re
import subprocess
import tempfile
import unittest


SOURCE_FRAMES = 300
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
            ("lsmas_video_get_info", c.c_int, [handle, c.POINTER(VideoInfo), error]),
            ("lsmas_video_get_frame_pts", c.c_int64, [handle, c.c_int32, error]),
            ("lsmas_video_get_pts_list", c.c_int32, [handle, c.POINTER(c.c_int64), c.c_int32, error]),
            ("lsmas_free", None, [c.c_void_p]),
        ):
            function = getattr(cls.native, name)
            function.restype, function.argtypes = result, arguments

        # Low-delay MPEG-2 gives each picture identical PTS and DTS in the source.
        cls.mpeg2 = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=30000/1001",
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
            # The gap before the first repeat distinguishes source PTS from output CFR.
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "mpegvideo", "-i", "pipe:0", "-c:v", "copy",
                "-bsf:v", r"setts=ts=floor(N*1001/30)+1500*gte(N\,120):time_base=1/1000", str(path),
            ], input=stream, check=True, timeout=15)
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

    def repeat_transport_stream(self, count):
        stream = bytearray(self.mpeg2)
        for offset in self.picture_flags[:count]:
            stream[offset] |= 0x02
        return subprocess.check_output([
            "ffmpeg", "-v", "error", "-fflags", "+genpts", "-r", "30000/1001", "-f", "mpegvideo", "-i", "pipe:0",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.25", "-map", "0:v", "-map", "1:a",
            "-c:v", "copy", "-c:a", "mp2", "-frames:v", str(count), "-muxdelay", "0", "-f", "mpegts", "pipe:1",
        ], input=stream, timeout=15)

    def open_forced_fps(self, path, repeat, with_audio):
        options = VideoOptions(stream_index=-1, threads=1, seek_threshold=10, fpsnum=25, fpsden=1, repeat=repeat)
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
            return info.fps_num, info.fps_den
        finally:
            close(handle)

    def test_strict_repeat_when_forced_fps_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = pathlib.Path(temp)
            timed, single, untimed = (directory / name for name in ("timed.ts", "single.ts", "untimed.ts"))
            stream = bytearray(self.repeat_transport_stream(8))
            timed.write_bytes(stream)
            single.write_bytes(self.repeat_transport_stream(1))
            # Remove the video PES timestamps, retaining the header size with stuffing.
            video_packets = list(re.finditer(b"\x00\x00\x01\xe0", stream))
            self.assertEqual(8, len(video_packets))
            for packet in video_packets:
                start = packet.start()
                self.assertTrue(stream[start + 7] & 0x80)
                stream[start + 7] = 0
                length = stream[start + 8]
                stream[start + 9:start + 9 + length] = b"\xff" * length
            untimed.write_bytes(stream)
            for with_audio in (False, True):
                with self.subTest(with_audio=with_audio):
                    self.assertEqual((25, 1), self.open_forced_fps(timed, 1, with_audio))
                    self.assertEqual((30000, 1001), self.open_forced_fps(single, 1, with_audio))
                    self.assertEqual((30000, 1001), self.open_forced_fps(untimed, 2, with_audio))
                    with self.assertRaisesRegex(RuntimeError, "repeat requested by input video, but unable to obey"):
                        self.open_forced_fps(untimed, 1, with_audio)

    def test_late_duplicate_selects_output_cadence_for_the_whole_clip(self):
        for first_repeat in (260, SOURCE_FRAMES - 1):
            with self.subTest(first_repeat=first_repeat):
                stream = bytearray(self.mpeg2)
                for offset in self.picture_flags[first_repeat:]:
                    stream[offset] |= 0x02  # repeat_first_field doubles a progressive picture
                pts = self.read_pts(stream, SOURCE_FRAMES + (SOURCE_FRAMES - first_repeat))
                first, second = pts[first_repeat:first_repeat + 2]
                self.assertIn(second - first, (33, 34), f"Repeated picture has PTS {first}, {second}")
                self.assertEqual(0, pts[0])
                self.assertLessEqual({b - a for a, b in zip(pts, pts[1:])}, {33, 34})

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
