"""Check native build preparation and provenance in temporary directories."""

import hashlib
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
import zipfile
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

    def test_release_zip_preserves_existing_members_and_adds_external_dwarf(self):
        output = self.root / "release"
        (output / ".debug").mkdir(parents=True)
        names = ("lsmasnative.dll", "lsmasnative.pdb", "build-manifest.txt", "libdovi-LICENSE.txt",
                 ".debug/lsmasnative.dll.debug")
        for name in names:
            (output / name).write_bytes(name.encode())
        build.package_release(output)
        archive, = output.glob("*.zip")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.assertEqual(f"lsmasnative-win64-akarinvs_{digest[:16]}.zip", archive.name)
        with zipfile.ZipFile(archive) as bundle:
            self.assertCountEqual(names, bundle.namelist())
            for name in names:
                self.assertEqual(name.encode(), bundle.read(name))

    def test_failed_publication_restores_existing_release_files(self):
        output, stage = self.root / "out", self.root / "stage"
        output.mkdir()
        stage.mkdir()
        (output / "lsmasnative.dll").write_bytes(b"previous DLL")
        (output / "lsmasnative.pdb").write_bytes(b"previous PDB")
        (stage / "lsmasnative.dll").write_bytes(b"new DLL")
        with self.assertRaises(FileNotFoundError):
            build.publish_files(stage, output, ["lsmasnative.dll", "lsmasnative.pdb"])
        self.assertEqual(b"previous DLL", (output / "lsmasnative.dll").read_bytes())
        self.assertEqual(b"previous PDB", (output / "lsmasnative.pdb").read_bytes())

    def test_ci_exports_distinct_cache_keys_and_pinned_toolchain(self):
        lines = subprocess.check_output([build.sys.executable, build.__file__, "--github-env"], text=True)
        env = dict(line.split("=", 1) for line in lines.splitlines())
        self.assertEqual(common.XCLANG_VERSION, env["XCLANG_VERSION"])
        self.assertEqual(common.build_key(build.toolchain_inputs()), env["NATIVE_TOOLCHAIN_KEY"])
        self.assertRegex(env["XCLANG_VERSION"], r"^\d+\.\d+\.\d+\.\d+$")
        self.assertEqual(env["XCLANG_VERSION"].rsplit(".", 1)[0], env["LLVM_VERSION"])
        self.assertEqual("x86_64-w64-mingw32", env["C_TARGET"])
        self.assertEqual("x86_64-pc-windows-gnullvm", env["RUST_TARGET"])
        self.assertNotEqual(env["FFMPEG_BUILD_KEY"], env["LIBDOVI_BUILD_KEY"])
        self.assertNotEqual(env["FFMPEG_PREFIX"], env["LIBDOVI_PREFIX"])

    def test_linux_ci_shares_xclang_but_not_target_archives(self):
        def recipe(target):
            lines = subprocess.check_output([build.sys.executable, build.__file__, "--target", target, "--github-env"], text=True)
            return dict(line.split("=", 1) for line in lines.splitlines())

        linux, windows = recipe("linux-x64"), recipe("win64")
        for key in ("XCLANG_VERSION", "XCLANG_SHA256", "LLVM_VERSION", "NATIVE_TOOLCHAIN_KEY", "FFMPEG_COMMIT"):
            self.assertEqual(windows[key], linux[key])
        self.assertEqual("x86_64-unknown-linux-gnu", linux["C_TARGET"])
        self.assertEqual(linux["C_TARGET"], linux["RUST_TARGET"])
        for key in ("FFMPEG_PREFIX", "LIBDOVI_PREFIX", "FFMPEG_BUILD_KEY", "LIBDOVI_BUILD_KEY"):
            self.assertNotEqual(windows[key], linux[key])

    def test_toolchain_cache_tracks_tools_independently_of_native_sources(self):
        original = common.build_key(build.toolchain_inputs())
        for pin in ("XCLANG_VERSION", "XCLANG_SHA256", "RUST_VERSION", "RUST_TARGET", "CARGO_C_VERSION", "CARGO_C_SHA256"):
            with self.subTest(pin=pin), mock.patch.dict(build.PINS, {pin: "changed"}):
                self.assertNotEqual(original, common.build_key(build.toolchain_inputs()))
        with mock.patch.dict(build.PINS, {"LIBDOVI_SHA256": "new source", "DAV1D_VERSION": "new source"}):
            self.assertEqual(original, common.build_key(build.toolchain_inputs()))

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
        for old in (None, [], {}, {"inputs": dict(self.inputs, build_script_sha256="previous-recipe")},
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
        with (mock.patch.object(build, "source_archive", return_value=self.root / "archive"),
              mock.patch.object(build, "run_tool", side_effect=failure)):
            with self.assertRaises(subprocess.CalledProcessError):
                build.build_ffmpeg(prefix, 2)
        self.assertEqual("previous build", marker.read_text())
        self.assertFalse((prefix / "include/lsmas_ffmpeg_contract.h").exists())

    def test_ffmpeg_only_builds_and_reuses_a_patched_prefix_without_rust(self):
        prefix = self.root / "build-deps/ffmpeg"

        def build_libraries(script, stage, jobs, repo, commit, mov, seek, dav1d, zlib, *, pins):
            self.assertEqual("x86_64-w64-mingw32", pins["C_TARGET"])
            self.assertFalse(prefix.exists())
            self.assertEqual((build.FFMPEG_SCRIPT, 2, build.FFMPEG_COMMIT), (script, jobs, commit))
            self.assertEqual((build.FFMPEG_PATCH, build.SEEK_PATCH), (mov, seek))
            (stage / "lib").mkdir(parents=True)
            (stage / "include").mkdir()
            for name in common.ARCHIVES:
                (stage / "lib" / name).write_bytes(name.encode())
            (stage / "lsmas-commit.txt").write_text(commit)
            for name in ("dav1d", "zlib"):
                (stage / f"{name}-version.txt").write_text(build.PINS[name.upper() + "_VERSION"])

        argv = ["build_akarin_native.py", "--ffmpeg-only", "--ffmpeg-prefix", str(prefix), "--jobs", "2"]
        with (mock.patch.object(build.sys, "platform", "linux"), mock.patch.object(build.sys, "argv", argv),
              mock.patch.object(build, "build_lock"), mock.patch.object(build, "source_archive"),
              mock.patch.object(build, "run_tool", side_effect=build_libraries) as recipe,
              mock.patch.object(build, "prepare_libdovi") as rust):
            build.main()
            common.verify_prefix(prefix, build.ffmpeg_inputs())
            build.main()
            recipe.assert_called_once()
            rust.assert_not_called()

    def test_cache_keys_track_their_toolchain_sources_and_patches(self):
        seek = self.root / "seek.patch"
        seek.write_bytes(b"seek fix\r\n")
        with mock.patch.object(build, "SEEK_PATCH", seek):
            original_ffmpeg = build.ffmpeg_inputs()
            original_dovi = build.dovi_inputs()
            ffmpeg_key = common.build_key(original_ffmpeg)
            self.assertEqual(ffmpeg_key, common.build_key(dict(reversed(list(original_ffmpeg.items())))))
            seek.write_bytes(b"seek fix\n")
            self.assertEqual(ffmpeg_key, common.build_key(build.ffmpeg_inputs()))
            self.assertEqual(hashlib.sha256(b"seek fix\n").hexdigest(), original_ffmpeg["ffmpeg_seek_patch_sha256"])
            self.assertEqual(common.text_sha256(build.FFMPEG_PATCH), original_ffmpeg["ffmpeg_patch_sha256"])
            seek.write_text("different seek fix")
            self.assertNotEqual(ffmpeg_key, common.build_key(build.ffmpeg_inputs()))
            self.assertEqual(original_dovi, build.dovi_inputs())
            for pin in ("XCLANG_VERSION", "XCLANG_SHA256", "RUST_VERSION", "RUST_TARGET", "LIBDOVI_SHA256",
                        "CARGO_C_VERSION", "CARGO_C_SHA256", "LIBDOVI_LOCK_SHA256", "DAV1D_SHA256", "ZLIB_SHA256",
                        "C_TARGET", "LLVM_VERSION"):
                with self.subTest(pin=pin):
                    before = build.ffmpeg_inputs()
                    with mock.patch.dict(build.PINS, {pin: "different"}):
                        c_only = pin == "C_TARGET" or pin.startswith(("DAV1D_", "ZLIB_"))
                        self.assertEqual(before != build.ffmpeg_inputs(), c_only or pin.startswith(("XCLANG_", "LLVM_")))
                        self.assertEqual(original_dovi != build.dovi_inputs(), not c_only)

    def test_dovi_cache_verifies_library_header_and_license_before_reuse(self):
        prefix = self.root / "build-deps/libdovi"

        def install(script, archive, stage, jobs, *, pins):
            self.assertEqual("x86_64-pc-windows-gnullvm", pins["RUST_TARGET"])
            for name in build.DOVI_FILES:
                (stage / name).parent.mkdir(parents=True, exist_ok=True)
                (stage / name).write_bytes(name.encode())

        with (mock.patch.object(build, "source_archive") as download,
              mock.patch.object(build, "run_tool", side_effect=install) as compile):
            build.prepare_libdovi(prefix, 2)
            build.prepare_libdovi(prefix, 2)
            compile.assert_called_once()
            download.assert_called_once()
            for count, name in enumerate(build.DOVI_FILES, start=2):
                with self.subTest(name=name):
                    (prefix / name).write_bytes(b"altered")
                    build.prepare_libdovi(prefix, 2)
                    self.assertEqual(name.encode(), (prefix / name).read_bytes())
                    self.assertEqual(count, compile.call_count)
            for corrupt_marker in (b"truncated", b"\xff"):
                with self.subTest(marker=corrupt_marker):
                    (prefix / build.DOVI_MARKER).write_bytes(corrupt_marker)
                    build.prepare_libdovi(prefix, 2)
                    self.assertEqual(build.dovi_inputs(), json.loads((prefix / build.DOVI_MARKER).read_text())["inputs"])

    def test_corrupt_cached_source_is_rejected_before_extraction(self):
        cache = self.root / "build-deps/package-cache"
        cache.mkdir(parents=True)
        archive = cache / "source.tar.gz"
        archive.write_bytes(b"incorrect")
        with mock.patch.object(build, "ROOT", self.root), self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            build.source_archive(archive.name, "unused", hashlib.sha256(b"expected").hexdigest())
        self.assertEqual(b"incorrect", archive.read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
