"""Build Akarin Win64 and Linux x64 libraries with xclang/LLD on Linux or Windows/WSL."""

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
LINUX_TARGET = "x86_64-unknown-linux-gnu"
NATIVE = ROOT / "src/LsmasNative"
PATCHES = NATIVE / "patches"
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


def run_tool(script, *args, pins):
    run("env", *(f"{key}={value}" for key, value in pins.items()), "bash", ROOT / TOOL_DRIVER, ROOT / script, *args)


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


def ffmpeg_inputs(pins=PINS):
    return dict(**compiler_inputs(), c_target=pins["C_TARGET"], ffmpeg_commit=FFMPEG_COMMIT,
                ffmpeg_patch_sha256=text_sha256(FFMPEG_PATCH),
                ffmpeg_seek_patch_sha256=text_sha256(SEEK_PATCH), build_script_sha256=text_sha256(ROOT / FFMPEG_SCRIPT),
                dav1d_version=PINS["DAV1D_VERSION"], dav1d_sha256=PINS["DAV1D_SHA256"],
                zlib_version=PINS["ZLIB_VERSION"], zlib_sha256=PINS["ZLIB_SHA256"])


def dovi_inputs(pins=PINS):
    names = ("LIBDOVI_VERSION", "LIBDOVI_SHA256", "LIBDOVI_LOCK_SHA256", "RUST_VERSION", "RUST_TARGET",
             "CARGO_C_VERSION", "CARGO_C_SHA256")
    return {**compiler_inputs(), **{name.lower(): pins[name] for name in names},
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


def ffmpeg_archives():
    dav1d, zlib = PINS["DAV1D_VERSION"], PINS["ZLIB_VERSION"]
    dav1d_src = source_archive(f"dav1d-{dav1d}.tar.gz",
                               f"https://codeload.github.com/videolan/dav1d/tar.gz/refs/tags/{dav1d}", PINS["DAV1D_SHA256"])
    zlib_src = source_archive(f"zlib-{zlib}.tar.gz",
                              f"https://codeload.github.com/madler/zlib/tar.gz/refs/tags/v{zlib}", PINS["ZLIB_SHA256"])
    return dav1d_src, zlib_src


def build_ffmpeg(prefix, jobs, pins=PINS):
    output_path(prefix)
    if prefix.exists() and any(prefix.iterdir()):
        identity = prefix / "lsmas-remote.txt"
        if not identity.is_file() or identity.read_text().strip().removesuffix(".git") != FFMPEG_REPO:
            raise ValueError(f"Cannot replace {prefix} without an Akarin FFmpeg build identity")
    dav1d_src, zlib_src = ffmpeg_archives()
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="akarin-ffmpeg-", dir=prefix.parent) as work:
        stage = Path(work) / "install"
        run_tool(FFMPEG_SCRIPT, stage, jobs, FFMPEG_REPO, FFMPEG_COMMIT, FFMPEG_PATCH, SEEK_PATCH, dav1d_src, zlib_src, pins=pins)
        if (stage / "lsmas-commit.txt").read_text().strip() != FFMPEG_COMMIT:
            raise ValueError(f"FFmpeg build did not use {FFMPEG_COMMIT}")
        for name, expected in (("dav1d", PINS["DAV1D_VERSION"]), ("zlib", PINS["ZLIB_VERSION"])):
            if (stage / f"{name}-version.txt").read_text().strip() != expected:
                raise ValueError(f"FFmpeg build used a different {name} version than the recipe")
        write_prefix_stamp(stage, ffmpeg_inputs(pins))
        replace_prefix(stage, prefix)


def prepare_ffmpeg(prefix, jobs, skip=False, rebuild=False, pins=PINS):
    if not rebuild:
        try:
            verify_prefix(prefix, ffmpeg_inputs(pins))
            return
        except (ValueError, OSError) as error:
            if skip:
                raise
            print(f"Building FFmpeg: {error}", flush=True)
    build_ffmpeg(prefix, jobs, pins)


def dovi_file_hashes(prefix):
    return {name: sha256(prefix / name) for name in DOVI_FILES}


def prepare_libdovi(prefix, jobs, pins=PINS):
    inputs = dovi_inputs(pins)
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
        run_tool(DOVI_SCRIPT, archive, stage, jobs, pins=pins)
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


def ffmpeg_source():
    cached = os.environ.get("LSMAS_FFMPEG_SOURCE")
    if cached:
        return Path(cached).resolve()
    repo = ROOT / "build-deps" / f"FFmpeg-{FFMPEG_COMMIT}.git"
    if not repo.exists():
        with tempfile.TemporaryDirectory(dir=repo.parent) as temp:
            stage = Path(temp) / "objects.git"
            run("git", "init", "-q", "--bare", stage)
            run("git", "-C", stage, "-c", "http.version=HTTP/1.1", "fetch", "-q", "--depth=1",
                FFMPEG_REPO, f"{FFMPEG_COMMIT}:refs/heads/lsmas")
            stage.rename(repo)
    return repo


def collect_sources(work, lsw, dovi, ffmpeg):
    source = work / "sources"
    # Retain the build inputs even for a dirty checkout. Keep unrelated local files out.
    native = source / "src/LsmasNative"
    (native / "patches").mkdir(parents=True)
    for path in (NATIVE / "lsmas_native.h", NATIVE / "lsmas_native.c", NATIVE / "lsmas_dovi_cache.h",
                 NATIVE / "lsmas_dovi_cache.c", NATIVE / "lsmas_dovi_rpu.h", NATIVE / "lsmas_dovi_rpu.c",
                 NATIVE / "lsmasnative.map", OBSERVER_PATCH, AUDIO_PATCH, FFMPEG_PATCH, SEEK_PATCH):
        shutil.copyfile(path, native / path.relative_to(NATIVE))
    shutil.copyfile(work / "version.h", source / "version.h")
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", "README.md", "scripts/setup_native_toolchain.sh", TOOL_DRIVER,
                 "scripts/build_akarin_native.py", "scripts/native_build_common.py", FFMPEG_SCRIPT, DOVI_SCRIPT,
                 "scripts/link_akarin_xclang.sh", "scripts/relink_linux_native.sh", "scripts/package_linux_native.sh",
                 "scripts/verify_linux_native.py",
                 "scripts/test_linux_native.c", "scripts/test_linux_release.sh"):
        (source / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / name, source / name)
    run("git", "-C", lsw, "archive", "--output", source / "L-SMASH-Works.tar.gz", LSW_COMMIT)
    run("git", "-C", ffmpeg, "archive", "--output", source / "FFmpeg.tar.gz", FFMPEG_COMMIT)
    for tarball in (*ffmpeg_archives(), dovi):
        shutil.copyfile(tarball, source / tarball.name)


def native_version(lsw_repo, lsw_ref):
    head = git(ROOT, "rev-parse", "HEAD")
    version = git(ROOT, "describe", "--tags", "--always", head)
    # Compare normalized content. A Windows working tree can have CRLF and different WSL stat data.
    if git(ROOT, "-c", "core.autocrlf=input", "-c", "core.safecrlf=false", "diff", "--name-only", head, "--"):
        version += "-dirty"
    defines = dict(LSMAS_NATIVE_VERSION=version, LSMAS_NATIVE_GIT_HEAD=head[:12], LSMAS_NATIVE_ZIG_VERSION="unused",
                   LSMAS_NATIVE_XCLANG_VERSION=PINS["XCLANG_VERSION"], LSMASHWORKS_GIT_URL=lsw_repo,
                   LSMASHWORKS_GIT_HEAD=LSW_COMMIT[:12], LSMASHWORKS_GIT_BRANCH=lsw_ref,
                   FFMPEG_GIT_URL=FFMPEG_REPO, FFMPEG_GIT_HEAD=FFMPEG_COMMIT[:12] + "+mov-audio-end+seek-init",
                   FFMPEG_GIT_BRANCH="lsmas", DAV1D_VERSION=PINS["DAV1D_VERSION"], ZLIB_VERSION_STR=PINS["ZLIB_VERSION"])
    header = "".join(f"#define {key} {json.dumps(value)}\n" for key, value in defines.items())
    return head, version, header


def package_linux(args, pins, stage, work, lsw, prefix, dovi, head, version):
    dovi_archive = source_archive(DOVI_ARCHIVE, DOVI_URL, PINS["LIBDOVI_SHA256"])
    shutil.copytree(dovi / "include", stage / "include")
    shutil.copyfile(NATIVE / "lsmas_native.h", stage / "include/lsmas_native.h")
    # The loader holds a mapping until process exit. Windows-backed mounts cannot
    # rename the staging directory while the shared object is still mapped.
    info = json.loads(subprocess.check_output([sys.executable, ROOT / "scripts/verify_linux_native.py", stage]))
    licenses = stage / "licenses"
    shutil.copytree(prefix / "share/licenses", licenses)
    shutil.copyfile(dovi / DOVI_LICENSE, licenses / "libdovi-LICENSE.txt")
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(ROOT / name, licenses / name)
    # The common sources carry individual ISC and xxHash BSD notices.
    notices = []
    for path in sorted((lsw / "common").iterdir()):
        comment, end, _ = path.read_bytes().partition(b"*/")
        if end and b"Copyright" in comment:
            notices.append(comment + end)
    if not notices:
        raise ValueError("No license notices found in L-SMASH-Works common sources")
    (licenses / "L-SMASH-Works.txt").write_bytes(b"\n\n".join(notices) + b"\n")
    collect_sources(work, lsw, dovi_archive, pins["LSMAS_FFMPEG_SOURCE"])
    run_tool("scripts/package_linux_native.sh", work, stage, prefix, dovi_archive, pins=pins)
    manifest = dict(variant="akarinvs", target=pins["C_TARGET"], cpu="x86-64", configuration="Release", revision=head,
                    version=version, lsmashworks_repo=args.lsmas_works_repo, lsmashworks_commit=LSW_COMMIT,
                    patches={p.name: text_sha256(p) for p in sorted(PATCHES.glob("*.patch"))},
                    ffmpeg_repo=FFMPEG_REPO, ffmpeg=json.loads((prefix / "lsmas-build.json").read_text()),
                    libdovi_source=DOVI_URL, libdovi=dovi_inputs(pins), **info)
    (stage / "build-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    checksums = (f"{sha256(p)}  {p.relative_to(stage)}\n" for p in sorted(stage.rglob("*")) if p.is_file())
    (stage / "SHA256SUMS").write_text("".join(checksums), encoding="utf-8")


def build_native(args, prefix, dovi, pins):
    output = (ROOT / args.out_dir).resolve()
    linux = args.target == "linux-x64"
    if linux:
        output_path(output)
        if output.exists() and not (output / "build-manifest.json").is_file():
            raise ValueError(f"Refusing to replace an unidentified output directory: {output}")
    parent = output.parent if linux else output
    parent.mkdir(parents=True, exist_ok=True)
    head, version, version_header = native_version(args.lsmas_works_repo, args.lsmas_works_ref_label)
    with tempfile.TemporaryDirectory(prefix="akarin-source-") as work, tempfile.TemporaryDirectory(dir=parent) as staging:
        private, header, stage = Path(work) / "source", Path(work) / "version.h", Path(staging) / "install"
        prepare_source((ROOT / args.lsmas_works_dir).resolve(), args.lsmas_works_repo, args.lsmas_works_ref, private)
        header.write_text(version_header, encoding="utf-8")
        run_tool("scripts/link_akarin_xclang.sh", NATIVE, private / "common", prefix, dovi, header,
                 stage, "release" if linux or args.release else "debug", args.jobs, pins=pins)
        if linux:
            package_linux(args, pins, stage, Path(work), private, prefix, dovi, head, version)
            replace_prefix(stage, output)
            print(f"Built {output / 'liblsmasnative.so'}")
            return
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
    parser.add_argument("--target", choices=("win64", "linux-x64"), default="win64")
    parser.add_argument("--lsmas-works-dir", default="build-deps/L-SMASH-Works-AkarinVS")
    parser.add_argument("--lsmas-works-repo", default=LSW_REPO)
    parser.add_argument("--lsmas-works-ref", default=LSW_COMMIT)
    parser.add_argument("--lsmas-works-ref-label", default="master")
    parser.add_argument("--ffmpeg-prefix")
    parser.add_argument("--libdovi-prefix")
    parser.add_argument("--ffmpeg-only", action="store_true", help="Prepare the Akarin FFmpeg prefix and exit")
    parser.add_argument("--out-dir")
    parser.add_argument("--zig", help=argparse.SUPPRESS)
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--github-env", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--skip-ffmpeg", action="store_true")
    mode.add_argument("--rebuild-ffmpeg", action="store_true")
    args = parser.parse_args()
    linux = args.target == "linux-x64"
    pins = dict(PINS, C_TARGET=LINUX_TARGET, RUST_TARGET=LINUX_TARGET) if linux else PINS
    args.ffmpeg_prefix = args.ffmpeg_prefix or f"build-deps/ffmpeg-akarin-xclang-{args.target}"
    args.libdovi_prefix = args.libdovi_prefix or f"build-deps/libdovi-akarin-xclang-{args.target}"
    args.out_dir = args.out_dir or ("artifacts/native/linux-x64" if linux else "artifacts/native/win-x64")
    if args.github_env:
        env = dict(**pins, NATIVE_TOOLCHAIN_KEY=build_key(toolchain_inputs()),
                   FFMPEG_COMMIT=FFMPEG_COMMIT, FFMPEG_BUILD_KEY=build_key(ffmpeg_inputs(pins)),
                   FFMPEG_PREFIX=args.ffmpeg_prefix, LIBDOVI_BUILD_KEY=build_key(dovi_inputs(pins)),
                   LIBDOVI_PREFIX=args.libdovi_prefix)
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
        if linux and not args.ffmpeg_only:
            pins["LSMAS_FFMPEG_SOURCE"] = str(ffmpeg_source())
        prepare_ffmpeg(prefix, args.jobs, args.skip_ffmpeg, args.rebuild_ffmpeg, pins)
        if args.ffmpeg_only:
            print(f"FFmpeg prefix ready at {prefix}")
            return
        prepare_libdovi(dovi, args.jobs, pins)
        build_native(args, prefix, dovi, pins)


if __name__ == "__main__":
    main()
