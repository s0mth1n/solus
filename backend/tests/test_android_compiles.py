"""The accessibility package compiles.

The app module is not in CI's build path, so for a while nothing compiled it
and a type error sat on main: `Alarms.report(this)` inside `buildJsonObject`
passed a JSON builder where a Context was expected, and the app could not
build at all. This runs `scripts/android-compile-check.sh`, which compiles the
same sources against the real framework classes.

A toolchain that cannot be fetched skips with its reason, because a box with no
network is not evidence about the code. A compile error fails, with kotlinc's
own words in the failure message.
"""
import os
import pathlib
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "android-compile-check.sh"


def test_the_accessibility_package_compiles():
    assert SCRIPT.exists(), f"missing {SCRIPT}"
    assert os.access(SCRIPT, os.X_OK), f"{SCRIPT} is not executable"
    p = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True, text=True, timeout=1800,
        cwd=str(ROOT),
    )
    out = (p.stdout + p.stderr).strip()
    if p.returncode == 3:
        pytest.skip("toolchain unavailable: " + out[-400:])
    assert p.returncode == 0, (
        "the accessibility package does not compile:\n" + out[-4000:])
    assert "compiles" in out, out[-1000:]
