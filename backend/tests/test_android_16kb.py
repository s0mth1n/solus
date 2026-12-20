"""The Android app must be installable on a 16 KB-page device (issue #189).

Android 15+ devices may use 16 KB memory pages, and Android refuses to install
an app whose native code is not linked for them: the install shows "This app
isn't 16 KB-compatible. ELF alignment check failed". Two pinned build inputs
decide whether the APK is compatible:

* Chaquopy before 16.1.0 shipped its OpenSSL and SQLite stub libraries
  (libssl_chaquopy.so, libcrypto_chaquopy.so, libsqlite3_chaquopy.so) linked in
  4 KB mode; 16.1.0 links them in 16 KB mode (chaquo/chaquopy#1324).
* AGP before 8.5.1 packs native libraries without 16 KB zip alignment.

This test holds the floor on those pins so a downgrade cannot quietly take the
app back off 16 KB devices. The real measurement is
`python3 scripts/android_16kb_check.py <apk>`, which reads every PT_LOAD
alignment in every .so the APK carries, including the ones inside Chaquopy's
.imy requirement archives.
"""
import re
from pathlib import Path

CATALOG = Path(__file__).resolve().parents[2] / "android" / "gradle" / "libs.versions.toml"


def _version(name):
    text = CATALOG.read_text()
    match = re.search(rf'^{name} = "([^"]+)"', text, re.MULTILINE)
    assert match, f"{name} is not pinned in {CATALOG}"
    return tuple(int(part) for part in match.group(1).split("."))


def test_chaquopy_ships_16kb_aligned_stub_libraries():
    assert _version("chaquopy") >= (16, 1, 0), (
        "Chaquopy below 16.1.0 links libssl_chaquopy/libcrypto_chaquopy/"
        "libsqlite3_chaquopy in 4 KB mode, which Android 16 rejects on a 16 KB "
        "device (chaquo/chaquopy#1324)")


def test_agp_packs_native_libraries_16kb_aligned():
    assert _version("agp") >= (8, 5, 1), (
        "AGP below 8.5.1 packs native libraries without 16 KB zip alignment, "
        "so a 16 KB device cannot install the APK")
