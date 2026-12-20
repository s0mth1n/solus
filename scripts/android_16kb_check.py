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

Exit status, so this can gate a build and cannot be misread as one:

    0  every library is 16 KB aligned and zipalign verified the zip
    1  a library is below 16 KB, or zipalign says the zip is not aligned
    2  the script was called wrongly
    3  NOT CHECKED: no zipalign on this box can answer `-P 16`, so the zip
       alignment was not measured. Distinct from 0 on purpose - a check that
       did not run must not exit like a check that passed, or a CI step wires
       it in and reports success for a measurement nobody made.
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


def _build_tools_version(path):
    """The build-tools version a zipalign path sits in, for ordering."""
    parts = os.path.basename(os.path.dirname(path)).split(".")
    return tuple(int(part) if part.isdigit() else 0 for part in parts)


def zipalign_candidates():
    """Every zipalign we can find, newest build-tools first.

    Build-tools before 35 do not know `-P`: they print a usage dump and exit
    2. A glob hands those back in whatever order the filesystem keeps them,
    so with 34.0.0 and 35.0.0 both installed the check read the usage dump as
    a failed verification and printed "zip alignment (-P 16): FAILED" for an
    APK that zipalign 35.0.0 verifies as clean. Order by version and probe
    instead of trusting the first match.
    """
    found = []
    on_path = shutil.which("zipalign")
    if on_path is not None:
        found.append(on_path)
    found += glob.glob(os.path.join(os.environ.get("ANDROID_HOME", ""),
                                    "build-tools", "*", "zipalign"))
    return sorted(found, key=_build_tools_version, reverse=True)


def zipalign_check(apk):
    """(verdict, tool) for the APK's zip alignment, or (None, None).

    True and False are measurements: zipalign exits 0 when every entry is
    aligned and 1 when one is not. None means no zipalign here can answer the
    question, and the caller says that in words rather than reporting a
    failure it did not measure. Exit 2 is the usage error an older
    build-tools gives for `-P`, so the next candidate gets a turn.
    """
    for tool in zipalign_candidates():
        res = subprocess.run([tool, "-c", "-P", "16", "-v", "4", apk],
                             capture_output=True, text=True)
        if res.returncode == 0:
            return True, tool
        if res.returncode == 1:
            return False, tool
    return None, None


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
    aligned, tool = zipalign_check(apk)
    if aligned is None:
        print("zip alignment (-P 16): not checked - no zipalign here accepts -P 16 "
              "(build-tools 35 or newer)")
    else:
        print(f"zip alignment (-P 16): {'ok' if aligned else 'FAILED'} ({tool})")
    if bad or aligned is False:
        print("\nNot 16 KB compatible:", file=sys.stderr)
        for name, low, _ in bad:
            print(f"  {name} (PT_LOAD align {low})", file=sys.stderr)
        if aligned is False:
            print("  the APK's zip alignment: zipalign -c -P 16 failed", file=sys.stderr)
        return 1
    if aligned is None:
        # A CHECK THAT DID NOT RUN IS NOT A CHECK THAT PASSED (12-20). This
        # used to return 0, the same status as a verified APK, so a CI step
        # that wired this in would report success for a zip alignment nobody
        # measured - the same defect the rest of this change fixes, one level
        # up.
        print("\nNot checked: the zip alignment was not measured on this box.",
              file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
