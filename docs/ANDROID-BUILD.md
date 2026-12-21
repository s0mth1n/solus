# Building the Android app without Android Studio

The app module is not in CI's build path, so a type error or a hidden-API call
can sit on main unnoticed. `scripts/android-compile-check.sh` catches the first
kind on every test run. This file is for the second kind, and for producing an
APK: what to install, the exact commands, and the traps that cost an evening.

Written 12-17 while building `app-debug.apk` (52.5 MB, `dev.solus.app` 0.2.0)
on a plain Linux box with no Android Studio and no root.

## What the build needs

| Piece | Version used | Why |
| --- | --- | --- |
| JDK | 17 (Temurin 17.0.21.1) | AGP 8.7.3 refuses anything older |
| Gradle | 8.11.1 | the repo has **no wrapper**; AGP 8.7.3 needs 8.9+ |
| SDK platform | android-35 | `compileSdk = 35` |
| Build-tools | 35.0.0 | `aapt2`, `d8`, `zipalign` |
| Platform-tools | latest | `adb`, for installing |
| Host Python | 3.11+ | Chaquopy runs its build-time pip with it; `fpdf2` requires 3.11 |

## The commands

Everything below assumes `TC=/some/writable/dir` and a few seconds of patience;
the downloads are the cheap part on a fast box (the whole set is ~470 MB and
came down in about four seconds here).

```sh
TC=$HOME/android-toolchain
mkdir -p "$TC" && cd "$TC"

# JDK 17
curl -fsSL -o jdk17.tar.gz https://api.adoptium.net/v3/binary/latest/17/ga/linux/x64/jdk/hotspot/normal/eclipse
mkdir -p jdk && tar xzf jdk17.tar.gz -C jdk --strip-components=1

# Gradle (the repo has no wrapper)
curl -fsSL -o gradle.zip https://services.gradle.org/distributions/gradle-8.11.1-bin.zip
unzip -q gradle.zip

# SDK pieces, fetched directly: sdkmanager wants a JDK and a licence dance
# this box does not need
curl -fsSL -o platform-35.zip  https://dl.google.com/android/repository/platform-35_r02.zip
curl -fsSL -o build-tools.zip  https://dl.google.com/android/repository/build-tools_r35_linux.zip
curl -fsSL -o platform-tools.zip https://dl.google.com/android/repository/platform-tools-latest-linux.zip
mkdir -p sdk/platforms sdk/build-tools sdk/licenses
unzip -q platform-35.zip -d sdk/platforms          # -> sdk/platforms/android-35
unzip -q build-tools.zip  -d sdk/build-tools       # -> sdk/build-tools/android-15  (see below)
unzip -q platform-tools.zip -d sdk                 # -> sdk/platform-tools

# TRAP 1: the build-tools archive unpacks as `android-15`, not `35.0.0`.
# AGP looks for build-tools/<version>, so rename it or the build fails with
# "Failed to find Build Tools revision 35.0.0".
mv sdk/build-tools/android-15 sdk/build-tools/35.0.0

# AGP checks the licence hashes even when the packages came from a zip
printf '\n8933bad161af4178b1185d1a37fbf41ea5269c55\nd56f5187479451eabf01fb78af6dfcb131a6481e\n24333f8a63b6825ea9c5514f83c2829b004d1fee\n' > sdk/licenses/android-sdk-license

# A host interpreter for Chaquopy's pip (any 3.11+ will do)
curl -fsSL -o py312.tar.gz "https://github.com/astral-sh/python-build-standalone/releases/download/20241206/cpython-3.12.8+20241206-x86_64-unknown-linux-gnu-install_only.tar.gz"
tar xzf py312.tar.gz        # -> ./python/bin/python3
```

Then, in `android/`:

```sh
export JAVA_HOME=$TC/jdk
export ANDROID_HOME=$TC/sdk ANDROID_SDK_ROOT=$TC/sdk
export GRADLE_USER_HOME=$HOME/gradle-home          # keep caches off any quota'd volume
export PATH=$TC/jdk/bin:$TC/gradle-8.11.1/bin:$PATH
export SOLUS_BUILD_PYTHON=$TC/python/bin/python3   # see trap 2
printf 'sdk.dir=%s\n' "$TC/sdk" > local.properties

gradle :app:assembleDebug --console=plain
ls app/build/outputs/apk/debug/app-debug.apk
```

Verify what came out before installing anything:

```sh
$TC/sdk/build-tools/35.0.0/aapt2 dump badging app/build/outputs/apk/debug/app-debug.apk | head -4
$TC/sdk/build-tools/35.0.0/aapt2 dump xmltree --file AndroidManifest.xml \
    app/build/outputs/apk/debug/app-debug.apk | grep -iE "ProjectionService|AlarmReceiver"
```

## The traps

**Trap 1, the archive name.** `build-tools_r35_linux.zip` unpacks to
`android-15`. Rename it to `35.0.0` or AGP cannot find the revision.

**Trap 2, the host Python.** Chaquopy installs the app's Python requirements
with an interpreter on the host, and the default is whatever `python3` is on
PATH. `fpdf2` needs 3.11+, so a 3.10 host fails deep inside pip with
`ERROR: Package 'fpdf2' requires a different Python: 3.10.12 not in '>=3.11'`,
which never says where that interpreter came from. `SOLUS_BUILD_PYTHON` names
it; the build checks the path is executable and 3.11+, and fails at
configuration time with the reason if it is not. The interpreter is chosen once
and cached in the generated venv, so a wrong one has to be fixed by the setting
and not by changing PATH or deleting caches.

**Trap 3, the hidden-API jar.** `scripts/android-compile-check.sh` compiles
against Robolectric's `android-all`, which **includes hidden APIs**. A file can
compile there and fail the real SDK build - `MotionEvent.setDisplayId` and
`InputManager.injectInputEvent` did exactly that on 12-17. When the check
passes and the real build fails, the real build is right. Never add a hidden
call just because the check is green.

**Trap 4, quota'd volumes and short command timeouts.** A first build wants
~1.5 GB between the toolchain, the Gradle cache and `app/build`. On a box whose
writable volume has a 1 GB budget, every step slows to the point of hitting a
120-second command cap - unpacking the 64 MB platform alone took over two
minutes there. Put the toolchain and `GRADLE_USER_HOME` on ordinary local disk,
keep only the repo on the quota'd volume, and expect the first build to need
more than one command's worth of time: Gradle resumes from its cache, so
re-running the same command continues rather than restarts. The one exception
is a killed daemon, which fails that invocation outright; re-run it.

**Trap 5, no wrapper.** `./gradlew` does not exist here. Use the `gradle` from
the toolchain, at 8.9 or newer.

**Trap 6, a 1 CPU / 2 GB box and Gradle's default heap.** Measured 12-21 while
building the freetype wheel's APK. Gradle's daemon wants 3 GB by default and the
kernel kills it mid-build; all the build prints is
`Gradle build daemon disappeared unexpectedly (it may have been killed or may
have crashed)`, and the reason is only in `dmesg` (`Out of memory: Killed process
<java>`). Put this in `$GRADLE_USER_HOME/gradle.properties` and pass
`--no-daemon`:

```properties
org.gradle.jvmargs=-Xmx1100m -XX:MaxMetaspaceSize=400m -XX:+UseSerialGC
org.gradle.workers.max=1
org.gradle.parallel=false
kotlin.compiler.execution.strategy=in-process
```

A killed attempt can also leave a Kotlin compile daemon behind holding ~800 MB at
its own `-Xmx3g`, which is enough on this box to make the next attempt fail the
same way. Check for it before retrying (`ps -o pid,rss,cmd -C java`) and kill it.
With those settings the build runs at about 1.1 GB and takes ~5 minutes on one
core, resuming from cache across the 120-second command cap.

**Trap 7, an inherited `PYTHONPATH`.** If the shell exports `PYTHONPATH`, it
reaches Chaquopy's pip, which then walks every `sys.path` entry while installing
requirements. A sandbox exporting `PYTHONPATH=/pkg/:/root/` fails the build with

```
PermissionError: [Errno 13] Permission denied: '/root'
ERROR: pip returned exit status 2. For advice, see https://chaquo.com/chaquopy/doc/current/faq.html#faq-pip.
> Execution failed for task ':app:installDebugPythonRequirements'.
```

which never says where `/root` came from. `unset PYTHONPATH` before invoking
gradle; nothing in this build wants one.

## What this proves, and what it does not

A successful `assembleDebug` proves the app module compiles against the real
SDK, that resources and the manifest merge, and that Chaquopy's Python
packages install. It does not prove anything about runtime behaviour: the
projection consent flow, the VirtualDisplay, the frame encoding and the alarm
all need a device.

## Battery optimisation (Doze) exemption

The embedded agent serves HTTP on 127.0.0.1:8787. In deep Doze, or a while
after a natural screen-off, that socket stops answering unless the app is on
the device-idle whitelist; the foreground service and the wake lock are not
enough (B18; a retest with the whitelist passed 6 of 6). Services shows a
"Battery optimisation" row read straight from
`PowerManager.isIgnoringBatteryOptimizations` every time, and an "Allow in
background" button that opens Android's own exemption dialog (falling back to
the battery optimisation list) only when tapped. The phone ping sends
`battery_exempt` only from that same fresh read, and leaves it out when the
read fails, so an unknown is never reported as exempt (B19). The decision
logic is `android/core` `DozeExemption`. Whether Doze still blocks the socket
can only be proved on a phone:

```
adb forward tcp:8787 tcp:8787
T=$(adb shell run-as dev.solus.app cat files/solus/app_token)  # debug build
adb shell dumpsys deviceidle whitelist | grep dev.solus.app   # empty = not exempt
adb shell dumpsys battery unplug
adb shell input keyevent KEYCODE_POWER                         # screen off
adb shell dumpsys deviceidle force-idle                        # prints "Now forced in to deep idle mode"
curl -s -m 10 -H "Authorization: Bearer $T" http://127.0.0.1:8787/v1/health  # repeat over ~5 min
adb shell dumpsys deviceidle unforce && adb shell dumpsys battery reset
```

Any HTTP answer (even a 401) means the socket is up; a curl timeout is the
B18 failure. Run it once before tapping "Allow in background" (expect
timeouts) and once after (expect answers; the row should read Exempt and the
whitelist grep should show the package).


## 16 KB page sizes

Android 15+ devices may use 16 KB memory pages, and Android refuses to install
an app whose native code is not linked for them: the install shows "This app
isn't 16 KB-compatible. ELF alignment check failed" and names the libraries
(issue #189). A library is compatible when every `PT_LOAD` segment in its ELF
program headers is aligned to at least 16384 bytes; the APK also has to keep
its uncompressed `.so` entries 16 KB zip-aligned, which AGP does from 8.5.1.

Check a built APK rather than reading the dialog:

```sh
python3 scripts/android_16kb_check.py android/app/build/outputs/apk/debug/app-debug.apk
```

It reads every `.so` in the APK, including the ones inside Chaquopy's `.imy`
requirement archives (those are extracted at first run, so a 4 KB library there
fails on the device later and with a different message), and exits 1 if any is
below 16 KB. It runs `zipalign -c -P 16` too when build-tools is on PATH.

Measured on `app:assembleDebug`, arm64-v8a, 2026-12-19:

| Build input | Libraries below 16 KB |
| --- | --- |
| Chaquopy 16.0.0 (what this repo pinned before) | 4: `libssl_chaquopy.so`, `libcrypto_chaquopy.so`, `libsqlite3_chaquopy.so` (all `p_align` 4096) and `chaquopy/lib/libfreetype.so` from the freetype wheel |
| Chaquopy 17.2.0 | 1: `chaquopy/lib/libfreetype.so` |

The three `_chaquopy` stub libraries are fixed by Chaquopy itself: 16.1.0 is
the release that links OpenSSL and SQLite in 16 KB mode (chaquo/chaquopy#1324),
and 17.0.0 rebuilt the runtime (chaquo/chaquopy#1171). `libpython3.12.so`,
`libssl_python.so`, `libcrypto_python.so` and `libandroidx.graphics.path.so`
were already aligned, so the dialog's list came from an older APK than a build
of the current tree.

What is left is upstream, not in this repo: `chaquopy-freetype` 2.9.1-2 is the
newest Android wheel Chaquopy publishes (`https://chaquo.com/pypi-13.1/`), and
its `libfreetype.so` is still linked at 4 KB. Pillow's Android wheel needs it
and `fpdf2` needs Pillow, so the PDF path is the one that would still fail on a
16 KB device until that wheel is rebuilt. `docgen.available()` and the pdf
tool's refusal keep that a lost PDF rather than a crash, which
`backend/tests/test_pdf_without_a_renderer.py` holds.

### FreeType, the last 4 KB library (#37, 12-21)

Dropping the freetype wheel would have made the check go green by taking
TrueType text and image-based PDFs off every device, so it was rebuilt instead.
The app now installs a wheel of the same source with 16 KB alignment:

| Build input | Libraries below 16 KB |
| --- | --- |
| Chaquopy 17.2.0 + the rebuilt freetype wheel (measured 12-21) | 0 |

- `android/wheels/chaquopy_freetype-2.9.1.post3-py3-none-android_21_arm64_v8a.whl`
is FreeType 2.9.1 built with Chaquopy's own configure line
(`--without-harfbuzz --without-png`) plus `-Wl,-z,max-page-size=16384`, for the
same ABI and API level Chaquopy tagged its wheel with. `android/wheels/build-freetype-wheel.py`
builds it; `android/wheels/README.md` has the hash and the rebuild command.
- `android/app/build.gradle.kts` pins `chaquopy-freetype==2.9.1.post3` and points
pip at `android/wheels` with `--find-links`. The wheel lives in the repo rather
than on a host, so the build needs no network for it, every branch has it, and
nothing depends on chaquo.com still serving an artifact we did not build.
- The alignment is measured, never assumed. Read it out of the wheel and out of
the APK the build produces:

```sh
unzip -p android/wheels/chaquopy_freetype-2.9.1.post3-*.whl chaquopy/lib/libfreetype.so > /tmp/libfreetype.so
readelf -lW /tmp/libfreetype.so | grep LOAD        # 0x4000 on all three segments
python3 scripts/android_16kb_check.py android/app/build/outputs/apk/debug/app-debug.apk
# OK  assets/chaquopy/requirements-common.imy!chaquopy/lib/libfreetype.so PT_LOAD align=16384
# 79 native libraries, 0 below 16384 bytes
```

The rebuild exports the same 232 symbols as the published wheel, links the same
libraries (`libz.so`, `libdl.so`, `libc.so`) and keeps the same SONAME
(`libfreetype.so`), so Pillow's `_imagingft` loads it the way it loaded the old
one.

**Licence.** FreeType 2.9.1 is dual-licensed, FTL or GPLv2, mutually exclusive
(`docs/LICENSE.TXT` in its archive), and this project elects the FTL. FTL §2
requires, for redistribution in binary form, "a disclaimer that states that the
software is based in part of the work of the FreeType Team, in the distribution
documentation". The APK is the distribution here, so the notice is in the app:
`android/app/src/main/assets/licenses/NOTICES.txt` carries the disclaimer
sentence and `FTL.TXT` carries the licence text, both shown at
Settings > About > Third-party notices (`Notices.kt`). `FTL.TXT` also ships
inside the wheel's `.dist-info`, as Chaquopy's own wheel does.

`backend/tests/test_android_16kb.py` holds the pin, the wheel's alignment and the
notice sentence, so none of the three can quietly go away.

`backend/tests/test_android_16kb.py` holds the version floor (Chaquopy 16.1.0,
AGP 8.5.1) so a downgrade cannot take the app back off 16 KB devices without a
red test.
