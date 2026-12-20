#!/usr/bin/env python3
"""Check an APK's native libraries for 16 KB page compatibility.

    python3 scripts/android_16kb_check.py android/app/build/outputs/apk/debug/app-debug.apk

Android 15+ devices may use 16 KB memory pages, and Android refuses to install
an app whose native code is not linked for them: the install shows "This app
isn't 16 KB-compatible. ELF alignment check failed" and names the libraries.
A library is compatible when every PT_LOAD segment in its ELF program headers
is aligned to at least 16384 bytes, which is what the NDK's
`check_elf_alignment.sh` reports and what this script checks.

Every .so in the APK is checked, not only those under lib/: Chaquopy ships the
requirement wheels' libraries inside its .imy asset archives and extracts them
at first run, so a 4 KB library there fails on the device just as surely as one
in lib/, only later and with a different message.

Exit status is 1 when any library is below 16 KB, so this can gate a build.
"""
import glob
import io
import os
import shutil
import struct
import subprocess
import sys
import zipfile

MIN_ALIGN = 16384


def load_alignments(data):
    """PT_LOAD p_align values of a 64-bit little-endian ELF, or None."""
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return None
    e_phoff, = struct.unpack_from("<Q", data, 0x20)
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x36)
    out = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, = struct.unpack_from("<I", data, off)
        p_align, = struct.unpack_from("<Q", data, off + 0x30)
        if p_type == 1:  # PT_LOAD
            out.append(p_align)
    return out


def scan(archive, prefix=""):
    rows = []
    for info in archive.infolist():
        name = prefix + info.filename
        data = archive.read(info)
        if info.filename.endswith(".imy"):
            rows += scan(zipfile.ZipFile(io.BytesIO(data)), name + "!")
        elif info.filename.endswith(".so"):
            aligns = load_alignments(data)
            if aligns:
                rows.append((name, min(aligns), max(aligns)))
    return rows


def zipalign_check(apk):
    tool = shutil.which("zipalign")
    if tool is None:
        for cand in glob.glob(os.path.join(os.environ.get("ANDROID_HOME", ""),
                                           "build-tools", "*", "zipalign")):
            tool = cand
    if tool is None:
        return None
    res = subprocess.run([tool, "-c", "-P", "16", "-v", "4", apk],
                         capture_output=True, text=True)
    return res.returncode == 0


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    apk = argv[1]
    rows = scan(zipfile.ZipFile(apk))
    bad = [r for r in rows if r[1] < MIN_ALIGN]
    for name, low, high in sorted(rows):
        print(f"{'OK ' if low >= MIN_ALIGN else 'BAD'} {name} PT_LOAD align={low}")
    print(f"\n{len(rows)} native libraries, {len(bad)} below {MIN_ALIGN} bytes")
    aligned = zipalign_check(apk)
    if aligned is not None:
        print("zip alignment (-P 16): " + ("ok" if aligned else "FAILED"))
    if bad:
        print("\nNot 16 KB compatible:", file=sys.stderr)
        for name, low, _ in bad:
            print(f"  {name} (PT_LOAD align {low})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
