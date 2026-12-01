"""Build the Akarin Windows x64 DLL with xclang/LLD on Linux or Windows/WSL."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

# The embeddable Windows Python does not put the script directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_build_common import (
    FFMPEG_SCRIPT, PINS, ROOT, build_key, git, output_path, run, sha256, text_sha256,
    verify_prefix, write_prefix_stamp,
)

LSW_REPO = "https://github.com/AkarinVS/L-SMASH-Works.git"
LSW_COMMIT = "024ac718bca701e9175f663cbfd6589fc0c27fdb"
FFMPEG_REPO = "https://github.com/AkarinVS/FFmpeg"
FFMPEG_COMMIT = "7cb67626773e3a7fae6520fb9a853d6bd905f7a6"
FFMPEG_PREFIX = "build-deps/ffmpeg-akarin-xclang-win64"
DOVI_PREFIX = "build-deps/libdovi-akarin-xclang-win64"
PATCHES = ROOT / "src/LsmasNative/patches"
FFMPEG_PATCH = PATCHES / "akarin-ffmpeg-mov-audio-end.patch"
SEEK_PATCH = PATCHES / "akarin-ffmpeg-seek-init.patch"
AUDIO_PATCH = PATCHES / "akarin-audio-read-contract.patch"
OBSERVER_PATCH = PATCHES / "akarin-index-observer.patch"
DOVI_SCRIPT = "scripts/build_libdovi.sh"
DOVI_ARCHIVE = f"libdovi-{PINS['LIBDOVI_VERSION']}.tar.gz"
DOVI_URL = f"https://codeload.github.com/quietvoid/dovi_tool/tar.gz/refs/tags/libdovi-{PINS['LIBDOVI_VERSION']}"
TOOL_DRIVER = "scripts/run_native_tool.sh"
DOVI_MARKER = "lsmas-libdovi.json"
DOVI_LICENSE = "share/licenses/libdovi/LICENSE"
DOVI_FILES = ("lib/libdovi.a", "include/libdovi/rpu_parser.h", DOVI_LICENSE)
DWARF = ".debug/lsmasnative.dll.debug"
RELEASE_FILES = ("lsmasnative.dll", "lsmasnative.pdb", "build-manifest.txt", "libdovi-LICENSE.txt", DWARF)


def source_archive(filename, url, digest):
    cache = ROOT / "build-deps/package-cache"
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / filename
    if archive.is_file():
        if sha256(archive) != digest:
            raise ValueError(f"SHA-256 mismatch for {archive}; expected {digest}")
        return archive
    with tempfile.TemporaryDirectory(dir=cache) as work:
        download = Path(work) / filename
        with urllib.request.urlopen(url, timeout=90) as response, download.open("wb") as output:
            shutil.copyfileobj(response, output)
        if sha256(download) != digest:
            raise ValueError(f"SHA-256 mismatch for {url}; expected {digest}")
        download.replace(archive)
    return archive


def run_tool(script, *args):
    run("env", *(f"{key}={value}" for key, value in PINS.items()), "bash", ROOT / TOOL_DRIVER, ROOT / script, *args)


def prepare_source(directory, repo, ref, private):
    # Only a newly created cache is populated. An existing source tree, including
    # its HEAD, index and unstaged edits, is a read-only source of Git objects.
    if not directory.exists() or not any(directory.iterdir()):
        directory.parent.mkdir(parents=True, exist_ok=True)
        run("git", "clone", "--quiet", "--no-checkout", repo, directory)
        run("git", "-C", directory, "-c", "core.autocrlf=false", "switch", "--quiet", "--detach", LSW_COMMIT)
    commit = git(directory, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if commit != LSW_COMMIT:
        raise ValueError(f"Akarin source ref {ref} resolved to {commit}; expected {LSW_COMMIT}")
    run("git", "init", "--quiet", private)
    run("git", "-C", private, "fetch", "--quiet", "--depth=1", directory, commit)
    run("git", "-C", private, "-c", "core.autocrlf=false", "switch", "--quiet", "--detach", "FETCH_HEAD")
    run("git", "-C", private, "-c", "core.autocrlf=false", "apply", OBSERVER_PATCH, AUDIO_PATCH)


def toolchain_inputs():
    names = ("XCLANG_VERSION", "XCLANG_SHA256", "RUST_VERSION", "RUST_TARGET", "CARGO_C_VERSION", "CARGO_C_SHA256")
    return {name: PINS[name] for name in names}


def compiler_inputs():
    return dict(xclang_version=PINS["XCLANG_VERSION"], xclang_sha256=PINS["XCLANG_SHA256"],
                llvm_version=PINS["LLVM_VERSION"], tool_driver_sha256=text_sha256(ROOT / TOOL_DRIVER))


def ffmpeg_inputs():
    return dict(**compiler_inputs(), c_target=PINS["C_TARGET"], ffmpeg_commit=FFMPEG_COMMIT,
                ffmpeg_patch_sha256=text_sha256(FFMPEG_PATCH),
                ffmpeg_seek_patch_sha256=text_sha256(SEEK_PATCH), build_script_sha256=text_sha256(ROOT / FFMPEG_SCRIPT),
                dav1d_version=PINS["DAV1D_VERSION"], dav1d_sha256=PINS["DAV1D_SHA256"],
                zlib_version=PINS["ZLIB_VERSION"], zlib_sha256=PINS["ZLIB_SHA256"])


def dovi_inputs():
    names = ("LIBDOVI_VERSION", "LIBDOVI_SHA256", "LIBDOVI_LOCK_SHA256", "RUST_VERSION", "RUST_TARGET",
             "CARGO_C_VERSION", "CARGO_C_SHA256")
    return {**compiler_inputs(), **{name.lower(): PINS[name] for name in names},
            "build_script_sha256": text_sha256(ROOT / DOVI_SCRIPT)}


def replace_prefix(stage, prefix):
    previous = stage.parent / "previous"
    if prefix.exists():
        prefix.rename(previous)
    try:
        stage.rename(prefix)
    except OSError:
        if previous.exists():
            previous.rename(prefix)
        raise


def build_ffmpeg(prefix, jobs):
    output_path(prefix)
    if prefix.exists() and any(prefix.iterdir()):
        identity = prefix / "lsmas-remote.txt"
        if not identity.is_file() or identity.read_text().strip().removesuffix(".git") != FFMPEG_REPO:
            raise ValueError(f"Cannot replace {prefix} without an Akarin FFmpeg build identity")
    dav1d, zlib = PINS["DAV1D_VERSION"], PINS["ZLIB_VERSION"]
    dav1d_src = source_archive(f"dav1d-{dav1d}.tar.gz",
                               f"https://codeload.github.com/videolan/dav1d/tar.gz/refs/tags/{dav1d}", PINS["DAV1D_SHA256"])
    zlib_src = source_archive(f"zlib-{zlib}.tar.gz",
                              f"https://codeload.github.com/madler/zlib/tar.gz/refs/tags/v{zlib}", PINS["ZLIB_SHA256"])
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="akarin-ffmpeg-", dir=prefix.parent) as work:
        stage = Path(work) / "install"
        run_tool(FFMPEG_SCRIPT, stage, jobs, FFMPEG_REPO, FFMPEG_COMMIT, FFMPEG_PATCH, SEEK_PATCH, dav1d_src, zlib_src)
        if (stage / "lsmas-commit.txt").read_text().strip() != FFMPEG_COMMIT:
            raise ValueError(f"FFmpeg build did not use {FFMPEG_COMMIT}")
        for name, expected in (("dav1d", dav1d), ("zlib", zlib)):
            if (stage / f"{name}-version.txt").read_text().strip() != expected:
                raise ValueError(f"FFmpeg build used a different {name} version than the recipe")
        write_prefix_stamp(stage, ffmpeg_inputs())
        replace_prefix(stage, prefix)


def prepare_ffmpeg(prefix, jobs, skip=False, rebuild=False):
    if not rebuild:
        try:
            verify_prefix(prefix, ffmpeg_inputs())
            return
        except (ValueError, OSError) as error:
            if skip:
                raise
            print(f"Building FFmpeg: {error}", flush=True)
    build_ffmpeg(prefix, jobs)


def dovi_file_hashes(prefix):
    return {name: sha256(prefix / name) for name in DOVI_FILES}


def prepare_libdovi(prefix, jobs):
    inputs = dovi_inputs()
    if prefix.exists() and any(prefix.iterdir()):
        marker = prefix / DOVI_MARKER
        if not marker.is_file():
            raise ValueError(f"Cannot replace {prefix} without a libdovi build identity")
        try:
            recorded = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(recorded, dict) and recorded.get("inputs") == inputs:
                if recorded.get("files") == dovi_file_hashes(prefix):
                    return
        except (json.JSONDecodeError, UnicodeDecodeError, FileNotFoundError) as error:
            print(f"Rebuilding incomplete libdovi prefix: {error}", flush=True)
    output_path(prefix)
    archive = source_archive(DOVI_ARCHIVE, DOVI_URL, PINS["LIBDOVI_SHA256"])
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="akarin-libdovi-", dir=prefix.parent) as work:
        stage = Path(work) / "install"
        stage.mkdir()
        run_tool(DOVI_SCRIPT, archive, stage, jobs)
        identity = {"inputs": inputs, "files": dovi_file_hashes(stage)}
        (stage / DOVI_MARKER).write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
        replace_prefix(stage, prefix)


def package_release(output):
    with tempfile.TemporaryDirectory(dir=output) as work:
        archive = Path(work) / "release.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for name in RELEASE_FILES:
                bundle.write(output / name, name)
        digest = sha256(archive)
        asset = output / f"lsmasnative-win64-akarinvs_{digest[:16]}.zip"
        archive.replace(asset)
    print(f"{digest}  {asset.name}")
    return asset


def publish_files(stage, output, names):
    # An open DLL or PDB can prevent replacement on Windows. Roll back the whole loose set on failure.
    backups = stage / "previous"
    replaced = []
    try:
        for name in names:
            target, backup = output / name, backups / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if not target.is_file():
                    raise ValueError(f"Expected a regular output file at {target}")
                backup.parent.mkdir(parents=True, exist_ok=True)
                target.replace(backup)
            replaced.append((target, backup))
            (stage / name).replace(target)
    except (OSError, ValueError):
        for target, backup in reversed(replaced):
            if backup.exists():
                backup.replace(target)
            else:
                target.unlink(missing_ok=True)
        raise


def build_native(args, prefix, dovi):
    output = (ROOT / args.out_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    head = git(ROOT, "rev-parse", "HEAD")
    version = git(ROOT, "describe", "--tags", "--always", head)
    # Compare normalized content. A Windows working tree can have CRLF and different WSL stat data.
    if git(ROOT, "-c", "core.autocrlf=input", "-c", "core.safecrlf=false", "diff", "--name-only", head, "--"):
        version += "-dirty"
    defines = dict(LSMAS_NATIVE_VERSION=version, LSMAS_NATIVE_GIT_HEAD=head[:12], LSMAS_NATIVE_ZIG_VERSION="unused",
                   LSMAS_NATIVE_XCLANG_VERSION=PINS["XCLANG_VERSION"], LSMASHWORKS_GIT_URL=args.lsmas_works_repo,
                   LSMASHWORKS_GIT_HEAD=LSW_COMMIT[:12], LSMASHWORKS_GIT_BRANCH=args.lsmas_works_ref_label,
                   FFMPEG_GIT_URL=FFMPEG_REPO, FFMPEG_GIT_HEAD=FFMPEG_COMMIT[:12] + "+mov-audio-end+seek-init",
                   FFMPEG_GIT_BRANCH="lsmas", DAV1D_VERSION=PINS["DAV1D_VERSION"], ZLIB_VERSION_STR=PINS["ZLIB_VERSION"])
    with tempfile.TemporaryDirectory(prefix="akarin-source-") as work, tempfile.TemporaryDirectory(dir=output) as staging:
        private, header, stage = Path(work) / "source", Path(work) / "version.h", Path(staging)
        prepare_source((ROOT / args.lsmas_works_dir).resolve(), args.lsmas_works_repo, args.lsmas_works_ref, private)
        header.write_text("".join(f"#define {key} {json.dumps(value)}\n" for key, value in defines.items()), encoding="utf-8")
        run_tool("scripts/link_akarin_xclang.sh", ROOT / "src/LsmasNative", private / "common", prefix, dovi, header,
                 stage, "release" if args.release else "debug", args.jobs)
        shutil.copy2(dovi / DOVI_LICENSE, stage / "libdovi-LICENSE.txt")
        dovi_recipe = dovi_inputs()
        manifest = dict(variant="akarinvs", lsmasnative_version=version, lsmasnative_git_head=head, zig_version="unused",
                        c_target=PINS["C_TARGET"], ffmpeg_repo=FFMPEG_REPO, ffmpeg_ref="lsmas",
                        ffmpeg_commit=FFMPEG_COMMIT, ffmpeg_patch_sha256=text_sha256(FFMPEG_PATCH),
                        ffmpeg_seek_patch_sha256=text_sha256(SEEK_PATCH), ffmpeg_build_key=build_key(ffmpeg_inputs()),
                        lsmashworks_repo=args.lsmas_works_repo, lsmashworks_ref=args.lsmas_works_ref_label,
                        lsmashworks_commit=LSW_COMMIT, observer_patch_sha256=text_sha256(OBSERVER_PATCH),
                        audio_patch_sha256=text_sha256(AUDIO_PATCH), libdovi_source=DOVI_URL, libdovi_package=DOVI_ARCHIVE,
                        libdovi_build_key=build_key(dovi_recipe), **dovi_recipe,
                        libdovi_archive_sha256=sha256(dovi / "lib/libdovi.a"), dll_sha256=sha256(stage / "lsmasnative.dll"),
                        pdb_sha256=sha256(stage / "lsmasnative.pdb"), dwarf_sha256=sha256(stage / DWARF))
        (stage / "build-manifest.txt").write_text("".join(f"{key}={value}\n" for key, value in manifest.items()),
                                                 encoding="utf-8", newline="\n")
        names = list(RELEASE_FILES)
        if args.release:
            names.append(package_release(stage).name)
        publish_files(stage, output, names)
    print(f"Built {output / 'lsmasnative.dll'}")


@contextmanager
def build_lock():
    # The same Linux process owns cache replacement for both Windows/WSL and native Linux callers.
    import fcntl
    deps = ROOT / "build-deps"
    deps.mkdir(exist_ok=True)
    with (deps / ".akarin-build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def build_in_wsl(args):
    command = ["wsl", "--cd", str(ROOT), "--exec", "python3", "scripts/build_akarin_native.py"]
    paths = {"lsmas_works_dir", "ffmpeg_prefix", "libdovi_prefix", "out_dir"}
    for key, value in vars(args).items():
        if key == "zig" or value is None or value is False:
            continue
        command.append("--" + key.replace("_", "-"))
        if value is True:
            continue
        if key in paths:
            path = Path(value)
            value = path.as_posix()
            if path.is_absolute():
                value = subprocess.check_output(["wsl", "--exec", "wslpath", "-a", value], text=True).strip()
        command.append(str(value))
    run(*command)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lsmas-works-dir", default="build-deps/L-SMASH-Works-AkarinVS")
    parser.add_argument("--lsmas-works-repo", default=LSW_REPO)
    parser.add_argument("--lsmas-works-ref", default=LSW_COMMIT)
    parser.add_argument("--lsmas-works-ref-label", default="master")
    parser.add_argument("--ffmpeg-prefix", default=FFMPEG_PREFIX)
    parser.add_argument("--libdovi-prefix", default=DOVI_PREFIX)
    parser.add_argument("--ffmpeg-only", action="store_true", help="Prepare the Akarin FFmpeg prefix and exit")
    parser.add_argument("--out-dir", default="artifacts/native/win-x64")
    parser.add_argument("--zig", help=argparse.SUPPRESS)
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--github-env", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--skip-ffmpeg", action="store_true")
    mode.add_argument("--rebuild-ffmpeg", action="store_true")
    args = parser.parse_args()
    if args.github_env:
        env = dict(**PINS, NATIVE_TOOLCHAIN_KEY=build_key(toolchain_inputs()),
                   FFMPEG_COMMIT=FFMPEG_COMMIT, FFMPEG_BUILD_KEY=build_key(ffmpeg_inputs()),
                   FFMPEG_PREFIX=FFMPEG_PREFIX, LIBDOVI_BUILD_KEY=build_key(dovi_inputs()), LIBDOVI_PREFIX=DOVI_PREFIX)
        for key, value in env.items():
            print(f"{key}={value}")
        return
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.zig:
        print("The --zig option is obsolete. The native build uses xclang.", file=sys.stderr)
    if sys.platform == "win32":
        build_in_wsl(args)
        return
    prefix = (ROOT / args.ffmpeg_prefix).resolve()
    dovi = (ROOT / args.libdovi_prefix).resolve()
    with build_lock():
        prepare_ffmpeg(prefix, args.jobs, args.skip_ffmpeg, args.rebuild_ffmpeg)
        if args.ffmpeg_only:
            print(f"FFmpeg prefix ready at {prefix}")
            return
        prepare_libdovi(dovi, args.jobs)
        build_native(args, prefix, dovi)


if __name__ == "__main__":
    main()
