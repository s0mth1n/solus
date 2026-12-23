#!/usr/bin/env bash
# Compile the Android command surface without gradle and without the SDK.
#
# The app module is not in CI's build path, so nothing compiled the
# accessibility package and a type error sat on main unnoticed
# (`Alarms.report(this)` inside buildJsonObject passed a JSON builder where a
# Context was expected). This script compiles the same sources against the real
# framework classes, which is enough to catch that whole class of mistake.
#
# It is not a build: it typechecks the package the agent drives the phone
# through. Compose screens are out of reach (androidx is not here) and nothing
# is run on a device.
#
# Usage: scripts/android-compile-check.sh
# Env:
#   SOLUS_ANDROID_CACHE  toolchain cache (default ${XDG_CACHE_HOME:-~/.cache}/solus-android-compile)
#   ANDROID_JAR          use this android.jar instead of downloading android-all
#   KOTLINC              use this kotlinc instead of downloading one
# Exit: 0 compiled, 1 did not compile, 3 toolchain unavailable.
set -uo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
CACHE=${SOLUS_ANDROID_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/solus-android-compile}
ANDROID_ALL=android-all-14-robolectric-10818077.jar
ANDROID_ALL_SHA=6be2218c6a53fe3c57bc22ebdc723edcb7270a8a6f187545708aa5c0ed813977
SER_JSON=kotlinx-serialization-json-jvm-1.7.3.jar
SER_JSON_SHA=b1e9138499ed8d20375edda3f2b1c95f3103a258eff6af9edc5ea07100f2b29c
SER_CORE=kotlinx-serialization-core-jvm-1.7.3.jar
SER_CORE_SHA=f0adde45864144475385cf4aa7e0b7feb27f61fcf9472665ed98cc971b06b1eb
KOTLIN_VER=2.0.21
KOTLIN_ZIP=kotlin-compiler-$KOTLIN_VER.zip
KOTLIN_ZIP_SHA=0352c0a45bd22f80f6b26e485cd04da8047baa5de54865281fb9f89a4a7bcf2a
MAVEN=https://repo1.maven.org/maven2
KOTLIN_URL=https://github.com/JetBrains/kotlin/releases/download/v$KOTLIN_VER/$KOTLIN_ZIP

unavailable() { echo "toolchain unavailable: $*" >&2; exit 3; }
mkdir -p "$CACHE" 2>/dev/null || unavailable "cannot create the cache at $CACHE"

# fetch URL DEST SHA256: download once, verify, keep.
fetch() {
    local url=$1 dest=$2 sha=$3 tmp="$2.part"
    if [ -s "$dest" ]; then
        echo "$sha  $dest" | sha256sum -c --status - 2>/dev/null && return 0
        rm -f "$dest"           # present but wrong: fetch it again
    fi
    command -v curl >/dev/null 2>&1 || unavailable "no curl to fetch $(basename "$dest")"
    curl -fsSL --retry 2 --max-time 900 -o "$tmp" "$url" \
        || { rm -f "$tmp"; unavailable "could not fetch $url"; }
    echo "$sha  $tmp" | sha256sum -c --status - \
        || { rm -f "$tmp"; unavailable "$(basename "$dest") did not match its checksum"; }
    mv "$tmp" "$dest"
}

# java is what runs the compiler
command -v java >/dev/null 2>&1 || unavailable "no java on PATH"

# the framework classes
if [ -n "${ANDROID_JAR:-}" ]; then
    [ -s "$ANDROID_JAR" ] || unavailable "ANDROID_JAR=$ANDROID_JAR is not a file"
else
    ANDROID_JAR="$CACHE/$ANDROID_ALL"
    fetch "$MAVEN/org/robolectric/android-all/14-robolectric-10818077/$ANDROID_ALL" \
        "$ANDROID_JAR" "$ANDROID_ALL_SHA"
fi

# kotlinc, from the environment, the PATH, or the cache
if [ -n "${KOTLINC:-}" ]; then
    KOTLINC_BIN=$KOTLINC
elif command -v kotlinc >/dev/null 2>&1; then
    KOTLINC_BIN=$(command -v kotlinc)
else
    if [ ! -x "$CACHE/kotlinc/bin/kotlinc" ]; then
        fetch "$KOTLIN_URL" "$CACHE/$KOTLIN_ZIP" "$KOTLIN_ZIP_SHA"
        if command -v unzip >/dev/null 2>&1; then
            unzip -q -o "$CACHE/$KOTLIN_ZIP" -d "$CACHE" || unavailable "could not unpack $KOTLIN_ZIP"
        else
            python3 -c "import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" \
                "$CACHE/$KOTLIN_ZIP" "$CACHE" || unavailable "could not unpack $KOTLIN_ZIP"
        fi
    fi
    KOTLINC_BIN=$CACHE/kotlinc/bin/kotlinc
fi
[ -x "$KOTLINC_BIN" ] || unavailable "kotlinc at $KOTLINC_BIN is not executable"
KLIB=$(cd "$(dirname "$KOTLINC_BIN")/../lib" 2>/dev/null && pwd) || unavailable "no lib dir beside $KOTLINC_BIN"
PLUGIN=$KLIB/kotlinx-serialization-compiler-plugin.jar
[ -s "$PLUGIN" ] || unavailable "no serialization plugin in $KLIB"

fetch "$MAVEN/org/jetbrains/kotlinx/kotlinx-serialization-json-jvm/1.7.3/$SER_JSON" "$CACHE/$SER_JSON" "$SER_JSON_SHA"
fetch "$MAVEN/org/jetbrains/kotlinx/kotlinx-serialization-core-jvm/1.7.3/$SER_CORE" "$CACHE/$SER_CORE" "$SER_CORE_SHA"

# what is compiled: the command surface, not the Compose screens
SRC=$(ls "$ROOT"/android/core/src/main/kotlin/dev/stick/core/*.kt \
         "$ROOT"/android/app/src/main/kotlin/dev/stick/app/Prefs.kt \
         "$ROOT"/android/app/src/main/kotlin/dev/stick/app/SecureStore.kt \
         "$ROOT"/android/app/src/main/kotlin/dev/stick/app/a11y/*.kt 2>/dev/null)
[ -n "$SRC" ] || unavailable "no sources found under $ROOT/android"

OUT=$(mktemp -d) || unavailable "no temp dir"
trap 'rm -rf "$OUT"' EXIT

# shellcheck disable=SC2086  # the file list is the point
"$KOTLINC_BIN" -nowarn -d "$OUT" \
    -cp "$ANDROID_JAR:$CACHE/$SER_JSON:$CACHE/$SER_CORE" \
    -Xplugin="$PLUGIN" $SRC
rc=$?
if [ $rc -ne 0 ]; then
    echo "the accessibility package does not compile (kotlinc exit $rc)" >&2
    exit 1
fi
n=$(find "$OUT" -name '*.class' | wc -l | tr -d ' ')
[ "$n" -gt 0 ] || { echo "kotlinc produced no classes" >&2; exit 1; }
echo "the accessibility package compiles: $n classes from $(echo "$SRC" | wc -l | tr -d ' ') files"
