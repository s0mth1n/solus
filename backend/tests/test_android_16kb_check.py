"""The 16 KB check has to be right about which byte is which.

scripts/android_16kb_check.py is the measurement #189 relies on: it reads the
PT_LOAD alignment out of every ELF the APK carries and fails the build when one
is below 16384. If its own offsets are wrong it would pass every APK silently,
so these tests build the ELF they check instead of trusting a real one:

* an ELF whose program headers sit at a non-zero e_phoff, so reading them from
  a fixed place or at the wrong field offset gives a different answer;
* one PT_LOAD at 4096 and one at 16384, so the flag has to depend on the
  value and not on the library existing;
* the same 4 KB library inside a Chaquopy .imy archive, which is where the
  requirement wheels' libraries actually live.
"""

import importlib.util
import struct
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "android_16kb_check.py"


def _elf_only(monkeypatch):
    """Make the zip half answer "aligned", so a test measures the ELF scan.

    THE RUNNER'S ZIPALIGN WAS ANSWERING FOR THESE TESTS (12-20). The APKs built
    here are synthetic: a zip with a made-up ELF and nothing aligning it. On a
    runner with a `zipalign` on PATH, `-c -P 16` exits 1 for such an APK, and
    since a failed alignment is a real failure (it used to be ignored),
    `test_a_16kb_library_passes` failed on run 50622011264 with `assert 1 == 0`
    - a machine property the test never meant to assert. The zipalign half has
    its own tests below, which set their own PATH and ANDROID_HOME.
    """
    monkeypatch.setattr(check, "zipalign_check", lambda _apk: (True, "stub"))


def _load_script():
    spec = importlib.util.spec_from_file_location("android_16kb_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load_script()

ELF64_HEADER = 64
PHDR_SIZE = 56


def make_elf(alignments, phoff=0x100):
    """A minimal ELF64 with one PT_LOAD per alignment, headers at `phoff`."""
    body = max(phoff + PHDR_SIZE * len(alignments), 0x200)
    data = bytearray(body)
    data[0:4] = b"\x7fELF"
    data[4] = 2          # ELFCLASS64
    data[5] = 1          # little endian
    data[6] = 1          # EV_CURRENT
    struct.pack_into("<Q", data, 0x20, phoff)
    struct.pack_into("<H", data, 0x34, ELF64_HEADER)
    struct.pack_into("<H", data, 0x36, PHDR_SIZE)
    struct.pack_into("<H", data, 0x38, len(alignments))
    for index, alignment in enumerate(alignments):
        at = phoff + index * PHDR_SIZE
        struct.pack_into("<I", data, at, 1)              # p_type = PT_LOAD
        struct.pack_into("<Q", data, at + 0x08, 0)       # p_offset
        struct.pack_into("<Q", data, at + 0x20, 0x10)    # p_filesz
        struct.pack_into("<Q", data, at + 0x28, 0x10)    # p_memsz
        struct.pack_into("<Q", data, at + 0x30, alignment)
    return bytes(data)


def make_apk(path, entries):
    with zipfile.ZipFile(path, "w") as apk:
        for name, payload in entries.items():
            apk.writestr(name, payload)
    return path


def test_alignments_are_read_from_the_program_header_offset():
    # a non-zero e_phoff: a reader that assumes the headers follow the ELF
    # header, or that reads p_memsz instead of p_align, gets 0x10 here
    alignments = check.load_alignments(make_elf([4096, 16384], phoff=0x400))
    assert alignments == [4096, 16384]


def test_a_4kb_library_is_flagged(tmp_path, monkeypatch):
    _elf_only(monkeypatch)
    apk = make_apk(tmp_path / "app-debug.apk", {
        "lib/arm64-v8a/libbad.so": make_elf([4096]),
        "lib/arm64-v8a/libgood.so": make_elf([16384]),
    })
    assert check.main(["android_16kb_check.py", str(apk)]) == 1


def test_a_16kb_library_passes(tmp_path, monkeypatch):
    _elf_only(monkeypatch)
    apk = make_apk(tmp_path / "app-debug.apk", {
        "lib/arm64-v8a/libgood.so": make_elf([16384]),
    })
    assert check.main(["android_16kb_check.py", str(apk)]) == 0


def test_a_library_inside_a_chaquopy_archive_is_checked(tmp_path):
    inner = tmp_path / "requirements-common.imy"
    with zipfile.ZipFile(inner, "w") as archive:
        archive.writestr("chaquopy/lib/libfreetype.so", make_elf([4096]))
    apk = make_apk(tmp_path / "app-debug.apk", {
        "lib/arm64-v8a/libgood.so": make_elf([16384]),
        "assets/chaquopy/requirements-common.imy": inner.read_bytes(),
    })
    assert check.main(["android_16kb_check.py", str(apk)]) == 1


def _fake_zipalign(directory, exit_code, body="Verification succesful"):
    """A zipalign stand-in that answers like build-tools at `exit_code`."""
    path = directory / "zipalign"
    path.write_text(f"#!/bin/sh\necho '{body}'\nexit {exit_code}\n")
    path.chmod(0o755)
    return path


def test_an_older_zipalign_is_not_read_as_a_failed_check(tmp_path, monkeypatch):
    """build-tools 34 exits 2 on -P 16, and the old code called that FAILED.

    The glob that found it returned whatever the filesystem kept first, so a
    clean APK could be reported as badly zip-aligned on a box that also had
    build-tools 35 installed. The newest capable tool has to be the one
    asked.
    """
    old = tmp_path / "sdk" / "build-tools" / "34.0.0"
    new = tmp_path / "sdk" / "build-tools" / "35.0.0"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    _fake_zipalign(old, 2, "zipalign: unknown option -P")
    capable = _fake_zipalign(new, 0)
    monkeypatch.setenv("ANDROID_HOME", str(tmp_path / "sdk"))
    monkeypatch.setenv("PATH", str(tmp_path))     # no zipalign on PATH

    verdict, tool = check.zipalign_check(str(tmp_path / "app-debug.apk"))

    assert verdict is True
    assert tool == str(capable)


def test_no_capable_zipalign_is_said_in_words_not_failed(tmp_path, monkeypatch, capsys):
    """A check that cannot run is not a check that failed."""
    old = tmp_path / "sdk" / "build-tools" / "34.0.0"
    old.mkdir(parents=True)
    _fake_zipalign(old, 2, "zipalign: unknown option -P")
    monkeypatch.setenv("ANDROID_HOME", str(tmp_path / "sdk"))
    monkeypatch.setenv("PATH", str(tmp_path))

    assert check.zipalign_check(str(tmp_path / "app-debug.apk")) == (None, None)

    apk = make_apk(tmp_path / "app-debug.apk", {
        "lib/arm64-v8a/libgood.so": make_elf([16384]),
    })
    # A CHECK THAT DID NOT RUN EXITS 3, NOT 0 (12-20). Returning 0 here was
    # the same defect this change fixes, one level up: a CI step would report
    # success for a zip alignment nobody measured.
    assert check.main(["android_16kb_check.py", str(apk)]) == 3
    out = capsys.readouterr().out
    assert "not checked" in out
    assert "FAILED" not in out
