"""The Android app is Stick (12-22): its label, its package and its sources say so.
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


def test_the_app_packages_the_stick_python_package():
    gradle = _read(APP, "build.gradle.kts")
    assert 'from("../../backend/stick") { into("stick") }' in gradle
    host = _read(APP, "src", "main", "kotlin", "dev", "stick", "app", "PythonHost.kt")
    assert 'getModule("stick.embed")' in host


def test_the_logo_has_a_place_waiting_for_it():
    note = _read(ROOT, "docs", "logo", "README.md")
    assert "a stick with a single leaf" in note
