#!/usr/bin/env python3
"""Build the 16 KB-aligned chaquopy-freetype wheel the app installs (#37).

Chaquopy publishes `chaquopy-freetype` 2.9.1-2 for android_21_arm64_v8a, and
its `libfreetype.so` is linked with 4 KB `PT_LOAD` alignment, so an APK that
carries it is refused by Android 15+ devices running 16 KB pages. Pillow's
Android wheel requires it (`chaquopy-freetype>=2.9.1`) and `fpdf2` requires
Pillow, so the PDF path is the one library left below 16 KB after the
Chaquopy 17.2.0 upgrade.

This script rebuilds the same source with the same configure line Chaquopy's
own recipe uses (`server/pypi/packages/chaquopy-freetype/build.sh` in
chaquo/chaquopy), adding only the linker flag that sets the maximum page size,
and repacks it as a wheel. Nothing in the build is new: same FreeType 2.9.1,
same ABI, same module set, same SONAME, same exported symbols.

    ./build-freetype-wheel.py --ndk /path/to/android-ndk-r27c \
        --freetype /path/to/freetype-2.9.1.tar.gz --out /path/to/out

The result is `chaquopy_freetype-2.9.1.post3-py3-none-android_21_arm64_v8a.whl`
in --out. Verify it with `scripts/android_16kb_check.py` (reads the .so out of
the .imy archive in a built APK) or directly:

    unzip -p <wheel> chaquopy/lib/libfreetype.so | readelf -lW /dev/stdin

Licence: FreeType 2.9.1 is dual-licensed (docs/LICENSE.TXT: FTL or GPLv2,
mutually exclusive). This project elects the FTL, which permits binary
redistribution provided the disclaimer reaches the distribution documentation
(FTL §2, "In-app notices" in docs/ANDROID-BUILD.md). `FTL.TXT` ships inside
the wheel's .dist-info, as it does in Chaquopy's own build.
"""
import argparse
import base64
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

VERSION = "2.9.1.post3"          # Chaquopy's 2.9.1 build 3: the same source, rebuilt
UPSTREAM_VERSION = "2.9.1"
ABI = "arm64-v8a"
API = 21                          # the API level Chaquopy tagged its wheel with
PLATFORM_TAG = f"android_{API}_{ABI.replace('-', '_')}"
DIST_INFO = f"chaquopy_freetype-{VERSION}.dist-info"
# Fixed mtime so a rebuild of the same inputs produces the same bytes.
EPOCH = (1980, 1, 1, 0, 0, 0)


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.check_call([str(c) for c in cmd], **kw)


def build(source: Path, ndk: Path, work: Path) -> Path:
    """Configure and build FreeType, returning the installed prefix."""
    toolchain = ndk / "toolchains" / "llvm" / "prebuilt" / "linux-x86_64" / "bin"
    if not (toolchain / f"aarch64-linux-android{API}-clang").exists():
        sys.exit(f"no {ABI} clang for API {API} under {toolchain}")

    src = work / "freetype"
    if not src.exists():
        run(["tar", "xzf", source, "-C", work])
        src = work / f"freetype-{UPSTREAM_VERSION}"

    root = work / "root"
    env = dict(os.environ)
    env.update(
        PATH=f"{toolchain}:{env['PATH']}",
        CC=f"aarch64-linux-android{API}-clang",
        AR="llvm-ar",
        RANLIB="llvm-ranlib",
        STRIP="llvm-strip",
    )
    # --without-harfbuzz --without-png is Chaquopy's own line; zlib is the
    # platform's libz.so, which is what the upstream wheel links against too.
    # -Wl,-z,max-page-size=16384 is the only addition: it sets the PT_LOAD
    # p_align of the linked .so to 16 KB.
    run(["./configure", "--host=aarch64-linux-android",
         "--without-harfbuzz", "--without-png",
         "--prefix=/usr/local",
         "CFLAGS=-fPIC -O2",
         "LDFLAGS=-Wl,-z,max-page-size=16384"],
        cwd=src, env=env)
    run(["make", f"-j{os.cpu_count() or 1}"], cwd=src, env=env)
    run(["make", "install", f"DESTDIR={root}"], cwd=src, env=env)

    prefix = root / "usr" / "local"
    # Chaquopy's build.sh: flatten include/freetype2 into include, drop the
    # static library and the share tree. libfreetype.la and the .pc file stay,
    # as they do in the published wheel; Chaquopy strips both from the APK.
    inc = prefix / "include"
    for item in (inc / "freetype2").iterdir():
        shutil.move(str(item), str(inc / item.name))
    (inc / "freetype2").rmdir()
    for lib in (prefix / "lib").glob("*.a"):
        lib.unlink()
    shutil.rmtree(prefix / "share", ignore_errors=True)
    return prefix


def pack(prefix: Path, out: Path) -> Path:
    """Write the wheel, mirroring the layout of Chaquopy's published one."""
    name = f"chaquopy_freetype-{VERSION}-py3-none-{PLATFORM_TAG}.whl"
    target = out / name
    rows = []   # (archive path, source path)

    for path in sorted((prefix / "include").rglob("*")):
        if path.is_file():
            rows.append((f"chaquopy/include/{path.relative_to(prefix / 'include')}", path))
    for name_ in ["libfreetype.so", "libfreetype.la", "pkgconfig/freetype2.pc"]:
        rows.append((f"chaquopy/lib/{name_}", prefix / "lib" / name_))

    ftl = Path(__file__).resolve().parent / "FTL.TXT"
    if not ftl.exists():
        sys.exit(f"missing {ftl}: the wheel carries FreeType's licence text")
    metadata = (f"Metadata-Version: 1.2\n"
                f"Name: chaquopy-freetype\n"
                f"Version: {VERSION}\n"
                f"Summary: FreeType {UPSTREAM_VERSION} for Android, rebuilt at 16 KB alignment\n"
                f"License: FTL\n"
                f"Download-URL: \n")
    wheel_meta = ("Wheel-Version: 1.0\n"
                  "Root-Is-Purelib: false\n"
                  "Generator: build-freetype-wheel.py\n"
                  "Build: 3\n"
                  f"Tag: py3-none-{PLATFORM_TAG}\n")

    def add(zf, arcname, data):
        info = zipfile.ZipInfo(arcname, date_time=EPOCH)
        info.external_attr = 0o644 << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(info, data)
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        return f"{arcname},sha256={digest},{len(data)}"

    record = []
    with zipfile.ZipFile(target, "w") as zf:
        for arcname, path in rows:
            record.append(add(zf, arcname, path.read_bytes()))
        record.append(add(zf, f"{DIST_INFO}/METADATA", metadata.encode()))
        record.append(add(zf, f"{DIST_INFO}/WHEEL", wheel_meta.encode()))
        record.append(add(zf, f"{DIST_INFO}/FTL.TXT", ftl.read_bytes()))
        record.append(f"{DIST_INFO}/RECORD,,")
        add(zf, f"{DIST_INFO}/RECORD", ("\n".join(record) + "\n").encode())
    return target


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ndk", required=True, type=Path, help="Android NDK root (r27c used for the shipped wheel)")
    ap.add_argument("--freetype", required=True, type=Path, help="freetype-2.9.1.tar.gz")
    ap.add_argument("--out", required=True, type=Path, help="directory to write the wheel into")
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        prefix = build(args.freetype.resolve(), args.ndk.resolve(), Path(tmp))
        wheel = pack(prefix, args.out)
    print(wheel)
    print("sha256", hashlib.sha256(wheel.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
