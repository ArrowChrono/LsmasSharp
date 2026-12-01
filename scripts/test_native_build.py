"""Check native build preparation and provenance in temporary directories."""

import hashlib
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("build_akarin_native", pathlib.Path(__file__).with_name("build_akarin_native.py"))
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
import native_build_common as common


class NativeBuildTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="native-build-")
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.prefix = self.root / "prefix"
        (self.prefix / "lib").mkdir(parents=True)
        (self.prefix / "include").mkdir()
        self.inputs = {"ffmpeg_commit": "a" * 40, "ffmpeg_patch_sha256": "patch-hash",
                       "dav1d_version": "test-dav1d", "zlib_version": "test-zlib",
                       "build_script_sha256": "recipe-hash"}
        for name in common.ARCHIVES:
            (self.prefix / "lib" / name).write_bytes(b"archive:" + name.encode())
        root_patch = mock.patch.object(common, "ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def test_matching_stamp_accepts_archives_and_writes_decoder_contract(self):
        common.write_prefix_stamp(self.prefix, self.inputs)
        marker = json.loads((self.prefix / "lsmas-build.json").read_text())
        self.assertEqual(self.inputs, marker["inputs"])
        self.assertEqual({name: hashlib.sha256(b"archive:" + name.encode()).hexdigest()
                          for name in common.ARCHIVES}, marker["archives"])
        self.assertEqual("#pragma once\n#define LSMAS_FFMPEG_MOV_AUDIO_END_FIXED 1\n",
                         (self.prefix / "include/lsmas_ffmpeg_contract.h").read_text())
        common.verify_prefix(self.prefix, self.inputs)

    def test_missing_or_old_stamp_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "no build identity"):
            common.verify_prefix(self.prefix, self.inputs)
        for old in ({}, {"inputs": dict(self.inputs, build_script_sha256="previous-recipe")},
                    {"inputs": dict(self.inputs, ffmpeg_commit="b" * 40)}):
            with self.subTest(marker=old):
                (self.prefix / "lsmas-build.json").write_text(json.dumps(old))
                with self.assertRaisesRegex(ValueError, "does not match the pinned"):
                    common.verify_prefix(self.prefix, self.inputs)

    def test_replaced_or_missing_archive_is_rejected(self):
        common.write_prefix_stamp(self.prefix, self.inputs)
        archive = self.prefix / "lib/libavformat.a"
        original = archive.read_bytes()
        archive.write_bytes(original + b"different-MOV-code")
        with self.assertRaisesRegex(ValueError, "libraries do not match"):
            common.verify_prefix(self.prefix, self.inputs)
        archive.write_bytes(original)
        common.verify_prefix(self.prefix, self.inputs)
        archive.unlink()
        with self.assertRaises(FileNotFoundError):
            common.verify_prefix(self.prefix, self.inputs)

    def test_missing_or_disabled_decoder_contract_is_rejected(self):
        common.write_prefix_stamp(self.prefix, self.inputs)
        header = self.prefix / "include/lsmas_ffmpeg_contract.h"
        header.write_text("#define LSMAS_FFMPEG_MOV_AUDIO_END_FIXED 0\n")
        with self.assertRaisesRegex(ValueError, "missing the MOV audio-end contract"):
            common.verify_prefix(self.prefix, self.inputs)
        header.unlink()
        with self.assertRaises(FileNotFoundError):
            common.verify_prefix(self.prefix, self.inputs)

    def test_ffmpeg_build_failure_preserves_the_existing_prefix(self):
        prefix = self.root / "build-deps/ffmpeg"
        prefix.mkdir(parents=True)
        (prefix / "lsmas-remote.txt").write_text(build.FFMPEG_REPO)
        marker = prefix / "lsmas-build.json"
        marker.write_text("previous build")
        failure = subprocess.CalledProcessError(1, ["bash", "build"])
        with mock.patch.object(build.sys, "platform", "linux"), mock.patch.object(build, "run", side_effect=failure):
            with self.assertRaises(subprocess.CalledProcessError):
                build.build_ffmpeg(prefix, 2)
        self.assertEqual("previous build", marker.read_text())
        self.assertFalse((prefix / "include/lsmas_ffmpeg_contract.h").exists())

    def test_ffmpeg_only_builds_and_reuses_a_patched_prefix_without_zig(self):
        prefix = self.root / "build-deps/ffmpeg"

        def build_libraries(*command):
            self.assertFalse(prefix.exists())
            self.assertEqual(2, command[-5])
            self.assertEqual(build.FFMPEG_COMMIT, command[-3])
            self.assertEqual(str(build.FFMPEG_PATCH), command[-1])
            stage = pathlib.Path(command[-2])
            (stage / "lib").mkdir(parents=True)
            (stage / "include").mkdir()
            for name in common.ARCHIVES:
                (stage / "lib" / name).write_bytes(name.encode())
            (stage / "lsmas-commit.txt").write_text(build.FFMPEG_COMMIT)
            for name in ("dav1d", "zlib"):
                (stage / f"{name}-version.txt").write_text(build.VERSIONS[f"{name}_version"])

        argv = ["build_akarin_native.py", "--ffmpeg-only", "--ffmpeg-prefix", str(prefix),
                "--jobs", "2", "--zig", "unavailable-zig"]
        with (mock.patch.object(build.sys, "platform", "linux"), mock.patch.object(build.sys, "argv", argv),
              mock.patch.object(build, "run", side_effect=build_libraries) as recipe):
            build.main()
            common.verify_prefix(prefix, build.ffmpeg_inputs())
            build.main()
            recipe.assert_called_once()

    def test_cache_key_tracks_only_the_pinned_ffmpeg_build_inputs(self):
        patch = self.root / "mov.patch"
        recipe = self.root / "build.sh"
        patch.write_bytes(b"change MOV end\r\n")
        recipe.write_bytes(b"build FFmpeg\n")
        versions = {"zig_version": "zig", "dav1d_version": "dav1d", "zlib_version": "zlib"}
        with mock.patch.multiple(build, ROOT=self.root, FFMPEG_PATCH=patch, FFMPEG_SCRIPT=recipe.name,
                                 FFMPEG_COMMIT="a" * 40, VERSIONS=versions):
            expected = {"ffmpeg_commit": "a" * 40, "dav1d_version": "dav1d", "zlib_version": "zlib",
                        "ffmpeg_patch_sha256": hashlib.sha256(b"change MOV end\n").hexdigest(),
                        "build_script_sha256": hashlib.sha256(b"build FFmpeg\n").hexdigest()}
            self.assertEqual(expected, build.ffmpeg_inputs())
            key = common.build_key(expected)
            self.assertEqual(key, common.build_key(dict(reversed(list(expected.items())))))
            versions["zig_version"] = "another Zig version"
            patch.write_bytes(b"change MOV end\n")
            self.assertEqual(key, common.build_key(build.ffmpeg_inputs()))
            for name in expected:
                with self.subTest(name=name):
                    self.assertNotEqual(key, common.build_key(dict(expected, **{name: "changed"})))


if __name__ == "__main__":
    unittest.main(verbosity=2)
