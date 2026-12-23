"""The Android app is Stick (12-22): its label, its package and its sources say so.

The app id changes with it (dev.solus.app to dev.stick.app), which Android
treats as a new app: the old one is uninstalled once by hand. The backend still
recognises the old package on a phone that has not been updated yet.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APP = os.path.join(ROOT, "android", "app")


def _read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return f.read()


def test_the_label_is_stick():
    strings = _read(APP, "src", "main", "res", "values", "strings.xml")
    assert re.search(r'<string name="app_name">Stick</string>', strings)


def test_the_package_is_dev_stick_app():
    gradle = _read(APP, "build.gradle.kts")
    assert 'namespace = "dev.stick.app"' in gradle
    assert 'applicationId = "dev.stick.app"' in gradle
    assert os.path.isdir(os.path.join(APP, "src", "main", "kotlin", "dev", "stick", "app"))
    assert not os.path.exists(os.path.join(APP, "src", "main", "kotlin", "dev", "solus"))


def test_the_app_packages_the_stick_python_package():
    gradle = _read(APP, "build.gradle.kts")
    assert 'from("../../backend/stick") { into("stick") }' in gradle
    host = _read(APP, "src", "main", "kotlin", "dev", "stick", "app", "PythonHost.kt")
    assert 'getModule("stick.embed")' in host and "solus.embed" not in host


def test_no_app_source_says_solus():
    bad = []
    for base in (os.path.join(ROOT, "android", "app", "src"),
                 os.path.join(ROOT, "android", "core", "src")):
        for dirpath, _dirs, files in os.walk(base):
            for name in files:
                if name.endswith((".kt", ".xml")):
                    text = _read(dirpath, name)
                    # STICK_* setting names stay until the install moves
                    if re.search(r"solus(?!_)", text, re.I):
                        bad.append(os.path.relpath(os.path.join(dirpath, name), ROOT))
    assert bad == []


def test_the_logo_has_a_place_waiting_for_it():
    note = _read(ROOT, "docs", "logo", "README.md")
    assert "a stick with a single leaf" in note
