"""Utilities for preparing and verifying the native build dependencies."""

import hashlib
import json
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
# xclang tags have the form <LLVM version>.<distribution revision>.
XCLANG_VERSION = "23.1.6.1"
PINS = {
    "XCLANG_VERSION": XCLANG_VERSION,
    "LLVM_VERSION": XCLANG_VERSION.rsplit(".", 1)[0],
    "C_TARGET": "x86_64-w64-mingw32",
    "XCLANG_SHA256": "6d46d5fc5b56c88f2529d7318f886b3dfa790e384a8ec42dfbc33d58af10eb7e",
    "DAV1D_VERSION": "1.5.3",
    "DAV1D_SHA256": "cbe212b02faf8c6eed5b6d55ef8a6e363aaab83f15112e960701a9c3df813686",
    "ZLIB_VERSION": "1.3.1",
    "ZLIB_SHA256": "17e88863f3600672ab49182f217281b6fc4d3c762bde361935e436a95214d05c",
    "RUST_VERSION": "1.99.1",
    "RUST_TARGET": "x86_64-pc-windows-gnullvm",
    "CARGO_C_VERSION": "0.10.24",
    "CARGO_C_SHA256": "503a6de066897b810051f2944e4157629c580d0e36219cddb39ad45116d0e8f5",
    "LIBDOVI_VERSION": "3.4.0",
    "LIBDOVI_SHA256": "8eac4d1c3134f53e8eb216db6450307a737425844113e480d1e9713c142a9fa2",
    "LIBDOVI_LOCK_SHA256": "5c9f344b8a49f684e409af8304e4e175618098c9b24ed8acafc5f1a469088814",
}
FFMPEG_SCRIPT = "scripts/build_ffmpeg_xclang.sh"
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
    if not isinstance(actual, dict) or actual.get("inputs") != expected:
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
