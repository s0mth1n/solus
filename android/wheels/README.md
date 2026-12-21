# android/wheels

The one wheel the app installs from this directory instead of from an index.

## chaquopy_freetype-2.9.1.post3-py3-none-android_21_arm64_v8a.whl

FreeType 2.9.1, the source behind Chaquopy's `chaquopy-freetype` 2.9.1-2 wheel,
rebuilt for arm64-v8a with every `PT_LOAD` segment aligned to 16 KB.

Why: Android 15+ devices on 16 KB pages refuse an APK carrying a 4 KB native
library, and Chaquopy's published freetype wheel is still linked at 4 KB. Pillow's
Android wheel requires it (`chaquopy-freetype>=2.9.1`) and `fpdf2` requires
Pillow, so the published wheel would have taken TrueType text and image-based
PDFs off those devices. Issue #37, and the "16 KB page sizes" section of
`docs/ANDROID-BUILD.md`.

| | |
| --- | --- |
| sha256 | `9e387514e071ea7f1465cf05b5d223bd94eb5fada37f10e17d9a8384f8538241` |
| source | `freetype-2.9.1.tar.gz`, sha256 `ec391504e55498adceb30baceebd147a6e963f636eb617424bcfc47a169898ce` |
| compiler | Android NDK r27c, `aarch64-linux-android21-clang` |
| configure | `--host=aarch64-linux-android --without-harfbuzz --without-png` (Chaquopy's own line) |
| flags | `CFLAGS=-fPIC -O2`, `LDFLAGS=-Wl,-z,max-page-size=16384` |
| links | `libz.so`, `libdl.so`, `libc.so`; SONAME `libfreetype.so` |
| symbols | the same 232 exported functions and objects as the published wheel |
| licence | FreeType License (FTL), elected from FreeType's FTL/GPLv2 dual licence; `FTL.TXT` here and in the wheel's `.dist-info` |

## Rebuilding it

```sh
python3 android/wheels/build-freetype-wheel.py \
  --ndk /path/to/android-ndk-r27c \
  --freetype /path/to/freetype-2.9.1.tar.gz \
  --out android/wheels
```

The build is the same one Chaquopy's `server/pypi/packages/chaquopy-freetype/build.sh`
does, plus the linker flag. The version is `2.9.1.post3` because it is build 3 of
2.9.1 in Chaquopy's numbering (1 and 2 are theirs), and a PEP 440 post-release
lets the app pin exactly this wheel with `chaquopy-freetype==2.9.1.post3`.

Check what came out rather than trusting the flag:

```sh
unzip -p android/wheels/chaquopy_freetype-2.9.1.post3-*.whl chaquopy/lib/libfreetype.so > /tmp/libfreetype.so
readelf -lW /tmp/libfreetype.so | grep LOAD     # 0x4000 on every PT_LOAD
```

## Why the wheel is in the repo and not on a host

It is 585 KB, it is only useful to this app, and keeping it in the tree means a
build works offline, works on every branch including this one before it merges,
and does not depend on a third party continuing to serve an artifact we did not
build. `android/app/build.gradle.kts` points pip at this directory with
`--find-links` and pins the version, so the published 2.9.1-2 wheel from
`https://chaquo.com/pypi-13.1/` is never chosen.

`backend/tests/test_android_16kb.py` holds the pin, the alignment and the licence
notice.
