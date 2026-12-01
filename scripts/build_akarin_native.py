"""Build the Akarin Windows x64 DLL on Windows (WSL for FFmpeg) or Linux."""

import argparse
import filecmp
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
    FFMPEG_SCRIPT, ROOT, VERSIONS, build_key, git, output_path, run, sha256,
    text_sha256, verify_prefix, write_prefix_stamp,
)

LSW_REPO = "https://github.com/AkarinVS/L-SMASH-Works.git"
LSW_COMMIT = "024ac718bca701e9175f663cbfd6589fc0c27fdb"
FFMPEG_REPO = "https://github.com/AkarinVS/FFmpeg"
FFMPEG_COMMIT = "7cb67626773e3a7fae6520fb9a853d6bd905f7a6"
FFMPEG_PREFIX = "build-deps/ffmpeg-lsmas-win64-local-mingw-static"
FFMPEG_PATCH = ROOT / "src/LsmasNative/patches/akarin-ffmpeg-mov-audio-end.patch"
AUDIO_PATCH = ROOT / "src/LsmasNative/patches/akarin-audio-read-contract.patch"
OBSERVER_PATCH = ROOT / "src/LsmasNative/patches/akarin-index-observer.patch"
DOVI_PACKAGE = "mingw-w64-x86_64-libdovi-3.4.0-1-any.pkg.tar.zst"
DOVI_URL = f"https://repo.msys2.org/mingw/mingw64/{DOVI_PACKAGE}"
DOVI_SHA256 = "371c8c7474c15d99b011e193d0413788a5d52098a3aee258c3977b78c5dda056"
DOVI_LICENSE = "share/licenses/libdovi/LICENSE"


def prepare_libdovi(deps):
    cache = deps / "package-cache"
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / DOVI_PACKAGE
    prefix = deps / "libdovi-3.4.0-win64"
    members = ("include/libdovi/rpu_parser.h", "lib/libdovi.a", DOVI_LICENSE)
    with tempfile.TemporaryDirectory(dir=cache) as work:
        stage = Path(work)
        package = archive
        if not archive.is_file():
            package = stage / DOVI_PACKAGE
            with urllib.request.urlopen(DOVI_URL, timeout=90) as response, package.open("wb") as output:
                shutil.copyfileobj(response, output)
        if sha256(package) != DOVI_SHA256:
            raise ValueError(f"SHA-256 mismatch for {package}; expected {DOVI_SHA256}")
        if package != archive:
            package.replace(archive)
        run("tar", "-xf", archive, "-C", stage, *(f"mingw64/{name}" for name in members))
        for name in members:
            src, dest = stage / "mingw64" / name, prefix / name
            if not dest.is_file() or not filecmp.cmp(src, dest, shallow=False):
                dest.parent.mkdir(parents=True, exist_ok=True)
                src.replace(dest)
    return prefix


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


def ffmpeg_inputs():
    return dict(ffmpeg_commit=FFMPEG_COMMIT, ffmpeg_patch_sha256=text_sha256(FFMPEG_PATCH),
                build_script_sha256=text_sha256(ROOT / FFMPEG_SCRIPT),
                dav1d_version=VERSIONS["dav1d_version"], zlib_version=VERSIONS["zlib_version"])


def build_ffmpeg(prefix, jobs):
    output_path(prefix)
    # Only replace directories that a previous FFmpeg build identified as Akarin outputs.
    if prefix.exists() and any(prefix.iterdir()):
        identity = prefix / "lsmas-remote.txt"
        if not identity.is_file() or identity.read_text().strip().removesuffix(".git") != FFMPEG_REPO:
            raise ValueError(f"Cannot replace {prefix} without an Akarin FFmpeg build identity")
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="akarin-ffmpeg-", dir=prefix.parent) as work:
        stage = Path(work) / "install"
        script = ROOT / FFMPEG_SCRIPT
        host = []
        if sys.platform == "win32":
            host = ["wsl", "--exec"]

        def host_path(path):
            if host:
                return subprocess.check_output([*host, "wslpath", "-a", path.as_posix()], text=True).strip()
            return str(path)

        # Build the MinGW tools and objects on the Linux filesystem, including on WSL.
        # The shared recipe owns only this scratch prefix and publishes after make install succeeds.
        run(*host, "bash", "-c", '''set -eu
work=$(mktemp -d -t lsmas-akarin.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
LSMAS_FFMPEG_PATCH="$6" bash "$1" "$work/install" "$2" 0 "$3" "$4"
cp -R "$work/install" "$5"
''', "bash", host_path(script), jobs, FFMPEG_REPO, FFMPEG_COMMIT, host_path(stage), host_path(FFMPEG_PATCH))
        if (stage / "lsmas-commit.txt").read_text().strip() != FFMPEG_COMMIT:
            raise ValueError(f"FFmpeg build did not use {FFMPEG_COMMIT}")
        for name in ("dav1d", "zlib"):
            if (stage / f"{name}-version.txt").read_text().strip() != VERSIONS[f"{name}_version"]:
                raise ValueError(f"FFmpeg build used a different {name} version than the recipe")
        write_prefix_stamp(stage, ffmpeg_inputs())
        previous = Path(work) / "previous"
        if prefix.exists():
            prefix.rename(previous)
        try:
            stage.rename(prefix)
        except OSError:
            if previous.exists():
                previous.rename(prefix)
            raise


def package_release(output):
    with tempfile.TemporaryDirectory(dir=output) as work:
        archive = Path(work) / "release.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for name in ("lsmasnative.dll", "lsmasnative.pdb", "build-manifest.txt", "libdovi-LICENSE.txt"):
                bundle.write(output / name, name)
        digest = sha256(archive)
        asset = output / f"lsmasnative-win64-akarinvs_{digest[:16]}.zip"
        archive.replace(asset)
    print(f"{digest}  {asset.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lsmas-works-dir", default="build-deps/L-SMASH-Works-AkarinVS")
    parser.add_argument("--lsmas-works-repo", default=LSW_REPO)
    parser.add_argument("--lsmas-works-ref", default=LSW_COMMIT)
    parser.add_argument("--lsmas-works-ref-label", default="master")
    parser.add_argument("--ffmpeg-prefix", default=FFMPEG_PREFIX)
    parser.add_argument("--ffmpeg-only", action="store_true", help="Prepare the Akarin FFmpeg prefix and exit")
    parser.add_argument("--out-dir", default="artifacts/native/win-x64")
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--github-env", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--skip-ffmpeg", action="store_true")
    mode.add_argument("--rebuild-ffmpeg", action="store_true")
    args = parser.parse_args()
    if args.github_env:
        print(f"ZIG_VERSION={VERSIONS['zig_version']}")
        print(f"FFMPEG_COMMIT={FFMPEG_COMMIT}")
        print(f"FFMPEG_BUILD_KEY={build_key(ffmpeg_inputs())}")
        print(f"FFMPEG_PREFIX={FFMPEG_PREFIX}")
        return
    if not args.ffmpeg_only:
        zig = shutil.which(args.zig)
        if not zig or subprocess.check_output([zig, "version"], text=True).strip() != VERSIONS["zig_version"]:
            parser.error(f"Use Zig {VERSIONS['zig_version']} on PATH or pass --zig")
    prefix = (ROOT / args.ffmpeg_prefix).resolve()
    if args.rebuild_ffmpeg:
        build_ffmpeg(prefix, args.jobs)
    else:
        try:
            verify_prefix(prefix, ffmpeg_inputs())
        except (ValueError, OSError) as error:
            if args.skip_ffmpeg:
                raise
            print(f"Building FFmpeg: {error}", flush=True)
            build_ffmpeg(prefix, args.jobs)
    if args.ffmpeg_only:
        print(f"FFmpeg prefix ready at {prefix}")
        return

    deps = ROOT / "build-deps"
    dovi = prepare_libdovi(deps)
    output = (ROOT / args.out_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    metadata = dict(lsmasnative_version=git(ROOT, "describe", "--tags", "--always", "--dirty"),
                    lsmasnative_git_head=git(ROOT, "rev-parse", "--short=12", "HEAD"),
                    lsmasnative_zig_version=VERSIONS["zig_version"], lsmashworks_git_url=args.lsmas_works_repo,
                    lsmashworks_git_head=LSW_COMMIT[:12], lsmashworks_git_branch=args.lsmas_works_ref_label,
                    ffmpeg_git_url=FFMPEG_REPO, ffmpeg_git_head=FFMPEG_COMMIT[:12] + "+mov-audio-end", ffmpeg_git_branch="lsmas",
                    dav1d_version=VERSIONS["dav1d_version"], zlib_version=VERSIONS["zlib_version"])
    with tempfile.TemporaryDirectory(prefix="akarin-", dir=deps) as work:
        private = Path(work) / "source"
        prepare_source((ROOT / args.lsmas_works_dir).resolve(), args.lsmas_works_repo, args.lsmas_works_ref, private)
        run(zig, "build", "--build-file", ROOT / "src/LsmasNative/build.zig", "--prefix", Path(work) / "install",
            "-Dtarget=x86_64-windows-gnu", "-Dffmpeg_static=true", f"-Dffmpeg_prefix={prefix}",
            f"-Dlibdovi_prefix={dovi}", f"-Dl_smash_works_dir={private}",
            "-Doptimize=" + ("ReleaseFast" if args.release else "Debug"),
            *(f"-D{key}={value}" for key, value in metadata.items()))
        for name in ("lsmasnative.dll", "lsmasnative.pdb"):
            shutil.copy2(Path(work) / "install/bin" / name, output / name)
    shutil.copy2(dovi / DOVI_LICENSE, output / "libdovi-LICENSE.txt")
    manifest = dict(variant="akarinvs", lsmasnative_version=metadata["lsmasnative_version"],
                    zig_version=VERSIONS["zig_version"], ffmpeg_repo=FFMPEG_REPO,
                    ffmpeg_ref="lsmas", ffmpeg_commit=FFMPEG_COMMIT, lsmashworks_repo=args.lsmas_works_repo,
                    lsmashworks_ref=args.lsmas_works_ref_label, lsmashworks_commit=LSW_COMMIT,
                    observer_patch_sha256=text_sha256(OBSERVER_PATCH), audio_patch_sha256=text_sha256(AUDIO_PATCH),
                    ffmpeg_patch_sha256=text_sha256(FFMPEG_PATCH), lsmasnative_git_head=git(ROOT, "rev-parse", "HEAD"),
                    dll_sha256=sha256(output / "lsmasnative.dll"), libdovi_package=DOVI_PACKAGE,
                    libdovi_sha256=DOVI_SHA256)
    (output / "build-manifest.txt").write_text("".join(f"{key}={value}\n" for key, value in manifest.items()),
                                              encoding="utf-8", newline="\n")
    print(f"Built {output / 'lsmasnative.dll'}")
    if args.release:
        package_release(output)


if __name__ == "__main__":
    main()
