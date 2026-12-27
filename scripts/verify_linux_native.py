"""Check the Linux runtime contract before handing a build to a consumer."""

import argparse
import ctypes
import json
import os
import re
import struct
import subprocess
from pathlib import Path

from native_build_common import sha256

GLIBC = {"libc.so.6", "libm.so.6", "libmvec.so.1", "libpthread.so.0", "libdl.so.2", "librt.so.1", "ld-linux-x86-64.so.2"}


def inspect_release(directory):
    library = directory / "liblsmasnative.so"
    if library.is_symlink() or not library.is_file():
        raise ValueError(f"Expected a regular file at {library}")
    with library.open("rb") as stream:
        ident, kind, machine = struct.unpack("<16sHH", stream.read(20))
    if ident[:6] != b"\x7fELF\x02\x01" or (kind, machine) != (3, 62):
        raise ValueError("Expected little-endian x86-64 ELF64 ET_DYN")

    def inspect(*args):
        return subprocess.check_output([*args, library], text=True, env=dict(os.environ, LC_ALL="C"))

    dynamic = inspect("readelf", "-dW")
    needed = re.findall(r"\(NEEDED\).*?\[(.*?)\]", dynamic)
    if not needed or set(needed) - GLIBC:
        raise ValueError(f"Unexpected DT_NEEDED list: {needed}")
    if re.search(r"RPATH|RUNPATH|TEXTREL", dynamic) or "[liblsmasnative.so]" not in dynamic:
        raise ValueError("Invalid SONAME, embedded search path or text relocations")
    versions = re.findall(r"Name: (\S+)", inspect("readelf", "-VW"))
    if not versions or any(not re.fullmatch(r"GLIBC_[0-9]+(?:\.[0-9]+)+", name) for name in versions):
        raise ValueError(f"Unexpected symbol versions: {versions}")
    highest = max(tuple(map(int, name.removeprefix("GLIBC_").split("."))) for name in versions)
    if highest > (2, 43):
        raise ValueError(f"Requires glibc newer than 2.43: {highest}")
    header = (directory / "include/lsmas_native.h").read_text(encoding="utf-8")
    expected = set(re.findall(r"^LSMAS_NATIVE_API .*?\b(lsmas_\w+)\s*\(", header, re.MULTILINE))
    exported = set(inspect("nm", "-Dj", "--defined-only").splitlines())
    if not expected or exported != expected:
        raise ValueError(f"Missing exports {expected - exported}, unexpected exports {exported - expected}")

    lib = ctypes.CDLL(str(library.absolute()), mode=os.RTLD_LOCAL | os.RTLD_NOW)
    lib.lsmas_get_versions_json_utf8.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    lib.lsmas_get_versions_json_utf8.restype = ctypes.c_void_p
    lib.lsmas_free.argtypes = [ctypes.c_void_p]
    lib.lsmas_free.restype = None
    raw = lib.lsmas_get_versions_json_utf8(None)
    if not raw:
        raise RuntimeError("lsmas_get_versions_json_utf8 failed")
    try:
        runtime = json.loads(ctypes.string_at(raw))
    finally:
        lib.lsmas_free(raw)
    api = lib.lsmas_get_api_version()
    if api != runtime["lsmasnative"]["api_version"] or not 0x010100 <= api < 0x020000:
        raise ValueError(f"Unsupported native API version {api:#x}")
    return dict(sha256=sha256(library), needed=needed, glibc_max=".".join(map(str, highest)),
                exports=sorted(exported), runtime=runtime)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(inspect_release(parser.parse_args().directory), indent=2))
