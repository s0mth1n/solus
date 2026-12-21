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
import zipfile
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


# The freetype wheel (#37). Chaquopy's published chaquopy-freetype 2.9.1-2 links
# libfreetype.so at 4 KB, and Pillow requires it, so after the Chaquopy 17.2.0
# upgrade it was the last library below 16 KB. The app installs a rebuild of the
# same source instead; these hold the pin, the artefact and the licence notice,
# so none of the three can go missing without a red test.

ANDROID = Path(__file__).resolve().parents[2] / "android"
WHEELS = ANDROID / "wheels"
APP_GRADLE = ANDROID / "app" / "build.gradle.kts"
ASSETS = ANDROID / "app" / "src" / "main" / "assets" / "licenses"
FREETYPE_VERSION = "2.9.1.post3"


def _freetype_wheel():
    found = sorted(WHEELS.glob(f"chaquopy_freetype-{FREETYPE_VERSION}-*.whl"))
    assert len(found) == 1, (
        f"expected exactly one chaquopy_freetype-{FREETYPE_VERSION} wheel in "
        f"{WHEELS}, found {[p.name for p in found]}")
    return found[0]


def test_the_app_installs_the_16kb_freetype_wheel():
    text = APP_GRADLE.read_text()
    assert f'"chaquopy-freetype=={FREETYPE_VERSION}"' in text, (
        "the app no longer pins the 16 KB freetype wheel, so Pillow pulls "
        "Chaquopy's 2.9.1-2 in and libfreetype.so is back at 4 KB")
    assert 'options("--find-links"' in text, (
        "the pin has no --find-links pointing at android/wheels, so pip would "
        "resolve chaquopy-freetype from chaquo.com instead of the local wheel")


def test_the_pinned_wheel_links_freetype_at_16kb():
    import importlib.util

    script = Path(__file__).resolve().parents[2] / "scripts" / "android_16kb_check.py"
    spec = importlib.util.spec_from_file_location("android_16kb_check", script)
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)

    wheel = _freetype_wheel()
    with zipfile.ZipFile(wheel) as archive:
        so = archive.read("chaquopy/lib/libfreetype.so")
    aligns = check.load_alignments(so)
    assert aligns, f"{wheel.name} carries no readable ELF at chaquopy/lib/libfreetype.so"
    assert min(aligns) >= 16384, (
        f"{wheel.name}: PT_LOAD alignments {aligns} are below 16384, so an "
        "Android 15+ device on 16 KB pages refuses to load it")


def test_the_wheel_carries_freetypes_licence_text():
    wheel = _freetype_wheel()
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if n.endswith("/FTL.TXT")]
        assert names, f"{wheel.name} does not carry FTL.TXT"
        shipped = archive.read(names[0])
    assert shipped == (WHEELS / "FTL.TXT").read_bytes()


def test_the_ftl_disclaimer_reaches_the_device():
    """FTL §2: binary redistribution needs the disclaimer in the documentation.

    The APK is the distribution, so the notice has to be inside it and readable
    on the phone (Settings > About > Third-party notices), not only in the repo.
    """
    notices = (ASSETS / "NOTICES.txt").read_text()
    assert "based in part of the work of the FreeType Team" in notices, (
        "the in-app notice is missing FTL §2's disclaimer sentence")
    assert "FreeType 2.9.1" in notices

    ftl = (ASSETS / "FTL.TXT").read_text()
    assert ftl == (WHEELS / "FTL.TXT").read_text(), (
        "the licence text shipped in the app is not the FTL from the FreeType "
        "2.9.1 archive that android/wheels/FTL.TXT holds")
    flat = " ".join(ftl.split())
    assert ("Redistribution in binary form must provide a disclaimer that "
            "states that the software is based in part of the work of the "
            "FreeType Team, in the distribution documentation") in flat, (
        "the shipped FTL.TXT is not the text §2's obligation comes from")
