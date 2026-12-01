"""Utilities for preparing and verifying the native build dependencies."""

import hashlib
import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
VERSIONS = {"zig_version": "0.17.0-dev.2131+d08989840", "dav1d_version": "1.5.3", "zlib_version": "1.3.1"}
FFMPEG_SCRIPT = "scripts/build_ffmpeg_lsmas_win64_local_mingw_static.sh"
ARCHIVES = ("libavcodec.a", "libavformat.a", "libavutil.a", "libswscale.a", "libswresample.a", "libdav1d.a", "libz.a")
CONTRACT = "#pragma once\n#define LSMAS_FFMPEG_MOV_AUDIO_END_FIXED 1\n"


def run(*command):
    subprocess.run([str(arg) for arg in command], cwd=ROOT, check=True)


def git(directory, *args):
    return subprocess.check_output(["git", "-C", str(directory), *args], text=True).strip()


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def text_sha256(path):
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def build_key(inputs):
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def prefix_contents(prefix):
    return {name: sha256(prefix / "lib" / name) for name in ARCHIVES}


def verify_prefix(prefix, expected):
    marker = prefix / "lsmas-build.json"
    if not marker.is_file():
        raise ValueError("FFmpeg prefix has no build identity; rebuild it with the native build script")
    actual = json.loads(marker.read_text(encoding="utf-8"))
    if actual.get("inputs") != expected:
        raise ValueError("FFmpeg prefix does not match the pinned sources, dependencies or patch; rebuild it")
    if actual.get("archives") != prefix_contents(prefix):
        raise ValueError("FFmpeg prefix libraries do not match their recorded build; rebuild it")
    if (prefix / "include/lsmas_ffmpeg_contract.h").read_text() != CONTRACT:
        raise ValueError("FFmpeg prefix is missing the MOV audio-end contract")


def write_prefix_stamp(prefix, expected):
    archives = prefix_contents(prefix)
    (prefix / "include/lsmas_ffmpeg_contract.h").write_text(CONTRACT, encoding="utf-8", newline="\n")
    (prefix / "lsmas-build.json").write_text(json.dumps({"inputs": expected, "archives": archives}, indent=2) + "\n", encoding="utf-8")


def output_path(value):
    path = (ROOT / value).resolve()
    if not any(base in path.parents for base in (ROOT / "build-deps", ROOT / "artifacts")):
        raise ValueError("Build outputs must be below this repository's build-deps or artifacts directory")
    return path
