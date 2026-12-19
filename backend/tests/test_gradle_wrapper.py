"""The documented Android build commands run from a clean clone.

docs/ANDROID-BUILD.md and issue #144 both give `./gradlew :app:assembleDebug`,
and there was no wrapper in the tree: on a fresh box there was nothing to run,
and every build fell back to a locally installed Gradle. The wrapper is four
files, and a missing one or a wrapper pinned to another Gradle version breaks
that command in a way nobody sees until they try it.
"""

import os
import re
from pathlib import Path

ANDROID = Path(__file__).resolve().parents[2] / "android"
WRAPPER = ANDROID / "gradle" / "wrapper"

FILES = ("gradlew", "gradlew.bat",
         "gradle/wrapper/gradle-wrapper.jar",
         "gradle/wrapper/gradle-wrapper.properties")

#: The Gradle AGP 8.7.3 is tested against (android/gradle/libs.versions.toml
#: pins AGP; the wrapper is what runs it).
GRADLE = "8.11.1"


def test_the_wrapper_is_in_the_tree():
    missing = [f for f in FILES if not (ANDROID / f).is_file()]
    assert not missing, (
        f"missing from android/: {missing} - the documented `cd android && "
        f"./gradlew ...` cannot run from a clean clone without them")


def test_the_wrapper_jar_is_the_real_one():
    jar = WRAPPER / "gradle-wrapper.jar"
    assert jar.stat().st_size > 10_000, (
        "gradle-wrapper.jar is a placeholder: it is what actually downloads "
        "and starts Gradle, and an empty one fails on the first run")


def test_gradlew_is_executable():
    assert os.access(ANDROID / "gradlew", os.X_OK), (
        "android/gradlew is not executable, so `./gradlew` fails with "
        "permission denied even though the file is there")


def test_the_wrapper_names_the_version_agp_is_tested_against():
    text = (WRAPPER / "gradle-wrapper.properties").read_text()
    match = re.search(r"^distributionUrl=.*gradle-([0-9][0-9.]*)-(?:bin|all)\.zip$",
                      text, re.MULTILINE)
    assert match, f"no distributionUrl naming a Gradle version in:\n{text}"
    assert match.group(1) == GRADLE, (
        f"the wrapper downloads Gradle {match.group(1)}; AGP 8.7.3 is tested "
        f"against {GRADLE}, and a build on another version fails or behaves "
        f"differently")
