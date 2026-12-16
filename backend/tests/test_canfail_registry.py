"""The registry behind scripts/canfail.py, checked without running it.

The script breaks a mechanism, runs one test and requires it to go red. These
tests hold the registry honest - every entry applies, every named test exists,
a manual entry carries its command - and prove the script's own verdicts on
synthetic entries, so a checker that could not fail would fail here.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import canfail  # noqa: E402

ROOT = canfail.ROOT


def entries():
    return canfail.load()


def test_every_entry_names_a_test_that_exists():
    for e in entries():
        test = str(e.get("test") or "")
        assert test, e
        path = test.split("::")[0]
        full = os.path.join(ROOT, "backend", path)
        assert os.path.exists(full), "%s names a test file that is gone" % (
            e.get("name"))


def test_every_automated_mutation_still_applies_exactly_once():
    for e in entries():
        if e.get("manual"):
            continue
        src = open(os.path.join(ROOT, str(e["file"])), encoding="utf-8").read()
        assert src.count(e["find"]) == 1, (
            "%s: the mutation matches %d places in %s, so it no longer covers "
            "what it claims" % (e.get("name"), src.count(e["find"]),
                                e["file"]))
        assert e["find"] != e["replace"], e.get("name")


def test_a_manual_entry_carries_its_command_in_the_test_docstring():
    for e in entries():
        if not e.get("manual"):
            continue
        got = canfail._docstring_of(e["test"])
        assert str(e["manual"]).strip() in got, (
            "%s is manual and %s does not carry the command that breaks it"
            % (e.get("name"), e["test"]))


def _fake(tmp_path, body="def test_ok():\n    assert True\n"):
    mod = tmp_path / "mod.py"
    mod.write_text("x = 1\n")
    test = tmp_path / "test_x.py"
    test.write_text(body)
    return mod, test


def test_the_check_catches_a_test_that_cannot_fail(tmp_path):
    mod, test = _fake(tmp_path)
    got = canfail.run_entry({"name": "blind", "file": str(mod),
                             "find": "x = 1", "replace": "x = 2",
                             "test": "%s::test_ok" % test}, str(tmp_path))
    assert got["verdict"] == "cannot_fail", got
    # and the mutation was put back even though the verdict was bad
    assert mod.read_text() == "x = 1\n"


def test_the_check_catches_a_test_that_is_red_without_the_mutation(tmp_path):
    mod, test = _fake(tmp_path, "def test_ok():\n    assert False\n")
    got = canfail.run_entry({"name": "always red", "file": str(mod),
                             "find": "x = 1", "replace": "x = 2",
                             "test": "%s::test_ok" % test}, str(tmp_path))
    assert got["verdict"] == "red_without_the_mutation", got


def test_the_check_catches_a_mutation_that_no_longer_applies(tmp_path):
    mod, test = _fake(tmp_path)
    got = canfail.run_entry({"name": "stale", "file": str(mod),
                             "find": "y = 9", "replace": "y = 10",
                             "test": "%s::test_ok" % test}, str(tmp_path))
    assert got["verdict"] == "stale", got


def test_the_check_passes_a_test_that_really_does_fail(tmp_path):
    mod, test = _fake(tmp_path, (
        "import os, sys\n"
        "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
        "import mod\n\n\ndef test_ok():\n"
        "    assert mod.x == 1\n"))
    got = canfail.run_entry({"name": "real", "file": str(mod),
                             "find": "x = 1", "replace": "x = 2",
                             "test": "%s::test_ok" % test}, str(tmp_path))
    assert got["verdict"] == "caught", got
    assert mod.read_text() == "x = 1\n"


def test_the_two_cases_from_tonight_are_in_the_registry():
    names = " ".join(e.get("name", "") for e in entries())
    assert "/new" in names, "the five-copy /new case is not registered"
    assert "first line" in names, "the test_core bound is not registered"
