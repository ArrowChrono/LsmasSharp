"""Exercise the Akarin cache with a short, container-signalled HEVC Dolby Vision clip."""

import argparse
import ctypes as c
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from contextlib import contextmanager

video_spec = importlib.util.spec_from_file_location("video_test", Path(__file__).with_name("test_native_repeat_pts.py"))
video_test = importlib.util.module_from_spec(video_spec)
video_spec.loader.exec_module(video_test)
VideoInfo, VideoOptions = video_test.VideoInfo, video_test.VideoOptions


class Curve(c.Structure):
    _fields_ = [("count", c.c_uint8), ("pivots", c.c_float * 9), ("method", c.c_uint8 * 8),
                ("poly", c.c_float * (8 * 3)), ("order", c.c_uint8 * 8),
                ("constant", c.c_float * 8), ("mmr", c.c_float * (8 * 3 * 7))]


class Metadata(c.Structure):
    _fields_ = [(name, c.c_int32) for name in ("valid", "no_residual", "depth", "denom", "has_l1")] + [
        ("offset", c.c_float * 3), ("nonlinear", c.c_float * 9), ("linear", c.c_float * 9),
        ("curves", Curve * 3), ("min_pq", c.c_float), ("max_pq", c.c_float),
        ("peak", c.c_float), ("average", c.c_float)]


Progress = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_char_p, c.c_int32)


class Native:
    def __init__(self, library):
        self.dll = c.CDLL(str(library.resolve()))
        ptr, out = c.c_void_p, c.POINTER(c.c_void_p)
        opt = c.POINTER(VideoOptions)
        for name, result, args in (
            ("lsmas_video_open_with_progress_utf8", ptr, [c.c_char_p, opt, Progress, ptr, out]),
            ("lsmas_av_open_with_progress_utf8", ptr, [c.c_char_p, opt, ptr, Progress, ptr, out]),
            ("lsmas_video_close", None, [ptr]), ("lsmas_video_get_info", c.c_int, [ptr, c.POINTER(VideoInfo), out]),
            ("lsmas_video_acquire_avframe", c.c_int, [ptr, c.c_int, out, out]),
            ("lsmas_video_release_frame", None, [ptr]), ("lsmas_free", None, [ptr]),
        ):
            fn = getattr(self.dll, name)
            fn.restype, fn.argtypes = result, args

    def call(self, fn, *args):
        err = c.c_void_p()
        result = fn(*args, c.byref(err))
        if err:
            try:
                raise RuntimeError(c.string_at(err).decode(errors="replace"))
            finally:
                self.dll.lsmas_free(err)
        return result

    @contextmanager
    def open(self, path, index, *, av=False, cache=True, cancel=False):
        options = VideoOptions(stream_index=-1, threads=2, seek_threshold=10, fpsden=1,
                               cache_index=int(cache), cachefile=str(index).encode(), soft_reset=1, repeat=1)
        messages = []

        @Progress
        def progress(_, message, percent):
            if b"Dolby Vision" in message:
                messages.append(percent)
                return int(cancel)
            return 0

        if av:
            handle = self.call(self.dll.lsmas_av_open_with_progress_utf8, str(path).encode(), c.byref(options), None, progress, None)
        else:
            handle = self.call(self.dll.lsmas_video_open_with_progress_utf8, str(path).encode(), c.byref(options), progress, None)
        if not handle:
            raise RuntimeError("video open returned a null handle")
        try:
            info = VideoInfo()
            if self.call(self.dll.lsmas_video_get_info, handle, c.byref(info)) != 0:
                raise RuntimeError("video info failed")
            yield handle, info.num_frames, messages
        finally:
            self.dll.lsmas_video_close(handle)

    def acquire(self, h, n):
        frame = c.c_void_p()
        if self.call(self.dll.lsmas_video_acquire_avframe, h, n, c.byref(frame)) != 0 or not frame:
            raise RuntimeError(f"could not acquire frame {n}")
        return frame

    def metadata(self, frame):
        fn = self.dll.lsmas_video_frame_get_dovi_metadata
        fn.argtypes = [c.c_void_p, c.POINTER(Metadata), c.POINTER(c.c_void_p)]
        result = Metadata()
        return self.call(fn, frame, c.byref(result)), result

    def read(self, h, n):
        frame = self.acquire(h, n)
        try:
            status, metadata = self.metadata(frame)
            if status != 0 or not metadata.valid:
                raise AssertionError(f"frame {n} has no usable Dolby Vision metadata")
            return bytes(metadata)
        finally:
            self.dll.lsmas_video_release_frame(frame)


class CacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.index = self.dir / "共享.lwi"
        self.side = self.index.with_suffix(".lwi.dovi")
        self.native = Native(ARGS.native_library)

    def unmarked_hevc(self, *, keep_rpu):
        # Remux through elementary HEVC to drop the container's DV configuration.
        # Both fixtures use the same base-layer pixels.
        media = self.dir / "unmarked.mp4"
        raw = self.dir / "video.hevc"
        packet_filter = "hevc_mp4toannexb" if keep_rpu else "hevc_mp4toannexb,filter_units=remove_types=62"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(ARGS.dv_media), "-map", "0:v:0", "-frames:v", "8",
                        "-c:v", "copy", "-bsf:v", packet_filter, str(raw)], check=True, timeout=20)
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(raw), "-c:v", "copy", "-tag:v", "hvc1", str(media)],
                       check=True, timeout=20)
        side_data = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                            "stream_side_data=side_data_type", "-of", "default=nw=1", str(media)],
                                           timeout=20)
        self.assertNotIn(b"DOVI configuration record", side_data)
        return media

    def test_unmarked_hevc_first_packet_rpu(self):
        media = self.unmarked_hevc(keep_rpu=True)
        with self.native.open(media, self.index) as (h, _, messages):
            self.assertTrue(self.side.is_file())
            self.assertEqual([], messages)
            expected = self.native.read(h, 0)
        self.side.unlink()
        original_index = self.index.read_bytes(), self.index.stat().st_mtime_ns
        with self.native.open(media, self.index) as (h, _, messages):
            self.assertTrue(messages)
            self.assertEqual(expected, self.native.read(h, 0))
        self.assertTrue(self.side.is_file())
        self.assertEqual(original_index, (self.index.read_bytes(), self.index.stat().st_mtime_ns))

    def test_unmarked_hevc_late_rpu(self):
        media = self.dir / "late-rpu.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(ARGS.dv_media), "-map", "0:v:0", "-frames:v", "48",
                        "-c:v", "copy", "-bsf:v", "hevc_mp4toannexb", "-tag:v", "hvc1", "-strict", "strict", str(media)],
                       check=True, timeout=20)
        probe = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream_side_data=side_data_type:packet=pos,size:frame=pkt_pos", "-of", "json", str(media)], timeout=20))
        self.assertNotIn("DOVI configuration record", [s["side_data_type"] for s in probe["streams"][0].get("side_data_list", [])])
        packets = [row for row in probe["packets_and_frames"] if row["type"] == "packet"]
        frames = [int(row["pkt_pos"]) for row in probe["packets_and_frames"] if row["type"] == "frame"]
        if len(packets) < 3:
            self.skipTest("late-RPU seek coverage needs a multi-frame DV clip")
        self.assertEqual(len(frames), len(packets))
        reference = Native(ARGS.reference_library) if ARGS.reference_library else self.native
        with reference.open(media, self.dir / "original.lwi") as (h, count, _):
            self.assertEqual(len(frames), count)
            expected = [reference.read(h, i) for i in range(count)]

        # Equal-sized filler NALs preserve all VCL data, timestamps and packet positions through B-frame reordering.
        with media.open("r+b") as file:
            for packet in packets[:min(17, count // 2)]:
                start, size = int(packet["pos"]), int(packet["size"])
                file.seek(start)
                data = file.read(size)
                pos, removed = 0, 0
                while pos < size:
                    length = int.from_bytes(data[pos:pos + 4], "big")
                    pos += 4
                    self.assertTrue(2 <= length <= size - pos)
                    if data[pos] >> 1 & 63 == 62:
                        self.assertGreaterEqual(length, 3)
                        file.seek(start + pos)
                        file.write(b"\x4c\x01" + b"\xff" * (length - 3) + b"\x80")
                        removed += 1
                    pos += length
                self.assertEqual(1, removed)
                expected[frames.index(start)] = None

        def check_frames(h, order):
            for n in order:
                frame = self.native.acquire(h, n)
                try:
                    status, value = self.native.metadata(frame)
                    if expected[n] is None:
                        self.assertEqual((1, 0), (status, value.valid), n)
                    else:
                        self.assertEqual((0, 1), (status, value.valid), n)
                        self.assertEqual(expected[n], bytes(value), n)
                finally:
                    self.native.dll.lsmas_video_release_frame(frame)

        with self.native.open(media, self.index) as (h, _, messages):
            self.assertTrue(self.side.is_file(), "fresh indexing missed the in-band RPU")
            check_frames(h, range(count))
            self.assertTrue(self.side.is_file())
            self.assertEqual([], messages, "a fresh LWI already reads all packets")
        snapshot = self.index.read_bytes(), self.index.stat().st_mtime_ns
        saved = self.side.read_bytes()
        first = next(i for i, value in enumerate(expected) if value is not None)
        order = [count - 1, 0, first, first - 1, count - 1, first]
        for companion in (b"truncated", None, saved):
            if companion is None:
                self.side.unlink()
            else:
                self.side.write_bytes(companion)
            if companion == saved:
                os.utime(self.side, (1700000000, 1700000000))
            with self.native.open(media, self.index) as (h, _, _):
                check_frames(h, order)
            if companion == saved:
                self.assertEqual(1700000000000000000, self.side.stat().st_mtime_ns)
            self.assertEqual(saved, self.side.read_bytes())
            self.assertEqual(snapshot, (self.index.read_bytes(), self.index.stat().st_mtime_ns))
        disabled = self.dir / "disabled.lwi"
        with self.native.open(media, disabled, cache=False) as (h, _, _):
            check_frames(h, order)
        self.assertFalse(disabled.exists())
        self.assertFalse(disabled.with_suffix(".lwi.dovi").exists())

    def test_container_display_matrix_on_native_frame(self):
        probe = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                         "stream_side_data=side_data_type,displaymatrix", "-of", "json",
                                         str(ARGS.dv_media)], timeout=20)
        blocks = json.loads(probe)["streams"][0].get("side_data_list", [])
        matrix = next((item["displaymatrix"] for item in blocks if item["side_data_type"] == "Display Matrix"), None)
        if matrix is None:
            self.skipTest("the input has no container display matrix")
        expected = [int(n) for row in matrix.strip().splitlines() for n in row.split(":", 1)[1].split()]
        get_side_data = self.native.dll.lsmas_video_frame_get_side_data
        get_side_data.argtypes = [c.c_void_p, c.c_int, c.POINTER(c.c_void_p), c.POINTER(c.c_int32), c.POINTER(c.c_void_p)]
        with self.native.open(ARGS.dv_media, self.index) as (handle, _, _):
            frame = self.native.acquire(handle, 0)
        try:
            data, size = c.c_void_p(), c.c_int32()
            status = self.native.call(get_side_data, frame, 7, c.byref(data), c.byref(size))  # DISPLAYMATRIX
            self.assertEqual(1, status, "acquired frame lost the container display matrix")
            self.assertEqual(9 * c.sizeof(c.c_int32), size.value)
            self.assertEqual(expected, list((c.c_int32 * 9).from_address(data.value)))
        finally:
            self.native.dll.lsmas_video_release_frame(frame)

    def test_ordinary_hevc(self):
        media = self.unmarked_hevc(keep_rpu=False)
        for av in (True, False):
            with self.native.open(media, self.index, av=av) as (h, _, messages):
                self.assertTrue(self.index.exists())
                self.assertFalse(self.side.exists())
                self.assertEqual([], messages)
                frame = self.native.acquire(h, 0)
                try:
                    if hasattr(self.native.dll, "lsmas_video_frame_get_dovi_metadata"):
                        status, result = self.native.metadata(frame)
                        self.assertEqual((1, 0), (status, result.valid))
                finally:
                    self.native.dll.lsmas_video_release_frame(frame)

    def test_dv_create_reuse_backfill_and_cancel(self):
        media = self.dir / ("片段" + ARGS.dv_media.suffix)
        shutil.copyfile(ARGS.dv_media, media)
        with self.native.open(media, self.index, av=True) as (h, count, messages):
            self.assertTrue(self.side.is_file(), "signalled DV did not create its independent cache")
            frames = [0, count // 2, count - 1, min(1, count - 1), 0]
            expected = [self.native.read(h, n) for n in frames]
            self.assertEqual([], messages, "fresh LWI should supply packets from its own scan")
            held = self.native.acquire(h, frames[1])
        try:
            self.assertEqual(expected[1], bytes(self.native.metadata(held)[1]))
        finally:
            self.native.dll.lsmas_video_release_frame(held)
        if ARGS.reference_library:
            oracle = Native(ARGS.reference_library)
            with oracle.open(media, self.dir / "reference.lwi") as (h, _, _):
                self.assertEqual([oracle.read(h, n) for n in frames], expected)
        os.utime(self.index, (1700000000, 1700000000))
        os.utime(self.side, (1700000000, 1700000000))
        index_snapshot = self.index.read_bytes(), self.index.stat().st_mtime_ns
        side_snapshot = self.side.read_bytes(), self.side.stat().st_mtime_ns
        with self.native.open(media, self.index) as (h, _, messages):
            self.assertEqual(expected, [self.native.read(h, n) for n in frames])
            self.assertEqual([], messages)
        self.assertEqual(side_snapshot, (self.side.read_bytes(), self.side.stat().st_mtime_ns))
        self.side.unlink()
        with self.assertRaises(RuntimeError):
            with self.native.open(media, self.index, cancel=True):
                self.fail("cancelled backfill succeeded")
        self.assertFalse(self.side.exists())
        for broken in (None, b"incomplete cache", side_snapshot[0][:-1] + bytes([side_snapshot[0][-1] ^ 1])):
            if broken is not None:
                self.side.write_bytes(broken)
            with self.native.open(media, self.index) as (h, _, messages):
                self.assertTrue(messages, "missing or invalid cache must be regenerated")
                self.assertEqual(expected, [self.native.read(h, n) for n in frames])
            self.assertEqual(index_snapshot, (self.index.read_bytes(), self.index.stat().st_mtime_ns))
            self.assertEqual(side_snapshot[0], self.side.read_bytes())
        no_cache = self.dir / "disabled.lwi"
        with self.native.open(media, no_cache, cache=False) as (h, _, _):
            self.assertEqual(expected, [self.native.read(h, n) for n in frames])
        self.assertFalse(no_cache.exists())
        self.assertFalse(no_cache.with_suffix(".lwi.dovi").exists())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-library", type=Path, required=True)
    parser.add_argument("--dv-media", type=Path, required=True)
    parser.add_argument("--reference-library", type=Path, help="Reference DLL that exposes frame metadata")
    ARGS, remaining = parser.parse_known_args()
    unittest.main(argv=[__file__, *remaining])
