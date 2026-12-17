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


# ---- the interpreter the wrapper runs (12-17) ----
#
# The wrapper used to call bare python3. On a box where that python has no
# pytest, every registered test "does not pass on a clean tree", so the summary
# read "N entries, N could not be failed" - a verdict about the interpreter
# wearing the registry's clothes. Both layers now refuse instead.

import subprocess  # noqa: E402
import pathlib  # noqa: E402
import pytest  # noqa: E402

WRAPPER = pathlib.Path(ROOT) / "backend" / "scripts" / "canfail-check.sh"
MODULE = pathlib.Path(ROOT) / "backend" / "scripts" / "canfail.py"


def _python_without_pytest(tmp_path) -> str:
    """A real interpreter with an empty site-packages, built here.

    A shell shim will not do: it execs the real python, so sys.executable
    inside the module is the one that HAS pytest and the guard passes. `-S`
    will not do either: the guard probes sys.executable without the flag, so
    the probe finds pytest while the run itself cannot.

    A venv without pip is a real interpreter whose sys.executable is itself and
    whose site-packages is empty, on any box, whatever the outer python has.
    Building it is asserted, not skipped: a test that skips when the
    environment is inconvenient is always-green on the box where it is
    convenient, which is the family this night was spent removing.
    """
    where = tmp_path / "no-pytest-venv"
    made = subprocess.run([sys.executable, "-m", "venv", "--without-pip",
                           str(where)], capture_output=True, text=True)
    assert made.returncode == 0, ("cannot build a venv for the fixture: "
                                  + made.stderr[-400:])
    bare = str(where / "bin" / "python")
    # the fixture's own claim, checked by asking that interpreter, not by a
    # marker this test set: a real subprocess import attempt must fail
    probe = subprocess.run([bare, "-c", "import pytest"],
                           capture_output=True, text=True)
    assert probe.returncode != 0, (
        "the fixture venv can import pytest, so it cannot test the refusal: "
        + probe.stdout[-200:])
    assert "pytest" in probe.stderr, probe.stderr[-200:]
    return bare


def test_the_wrapper_refuses_instead_of_calling_the_registry_stale(tmp_path):
    bare = _python_without_pytest(tmp_path)
    out = subprocess.run([str(WRAPPER)], capture_output=True, text=True,
                         env=dict(os.environ, CANFAIL_PYTHON=bare,
                                  PATH="/usr/bin:/bin"), cwd=str(ROOT))
    assert out.returncode == 2, (out.returncode, out.stdout, out.stderr)
    assert "could not be failed" not in out.stdout, out.stdout
    assert "refusing to run" in out.stderr, out.stderr


def test_the_module_refuses_without_pytest(tmp_path):
    bare = _python_without_pytest(tmp_path)
    out = subprocess.run([bare, str(MODULE), "--only", entries()[0]["name"]],
                         capture_output=True, text=True, cwd=str(ROOT))
    assert out.returncode == 2, (out.returncode, out.stdout, out.stderr)
    assert "could not be failed" not in out.stdout, out.stdout
    assert "cannot import pytest" in out.stderr, out.stderr


def test_the_wrapper_and_the_module_agree():
    name = entries()[0]["name"]
    env = dict(os.environ, CANFAIL_PYTHON=sys.executable)
    wrapper = subprocess.run([str(WRAPPER), "--only", name],
                             capture_output=True, text=True, env=env,
                             cwd=str(ROOT))
    module = subprocess.run([sys.executable, str(MODULE), "--only", name],
                            capture_output=True, text=True, cwd=str(ROOT))
    assert wrapper.returncode == 0, (wrapper.stdout, wrapper.stderr)
    assert module.returncode == 0, (module.stdout, module.stderr)
    assert (wrapper.stdout.strip().splitlines()[-1]
            == module.stdout.strip().splitlines()[-1]), (
        wrapper.stdout, module.stdout)


def test_an_override_that_cannot_run_is_not_a_suggestion(tmp_path):
    """CANFAIL_PYTHON set to a python without pytest refuses, even when
    another interpreter on PATH has it.

    The override used to be only the first candidate in the loop: its probe
    failed and the loop fell through to python3, so on a box where that python
    has pytest the wrapper ran anyway and the refusal path was unreachable -
    the green depended on the environment, which is the family this night was
    spent removing. The good python here is put FIRST on PATH, which is the
    gate's own arrangement.
    """
    bare = _python_without_pytest(tmp_path)
    good_dir = tmp_path / "good-bin"
    good_dir.mkdir()
    # a script, not a symlink: a symlinked venv python resolves its prefix
    # from the link's own directory and loses its site-packages, so it would
    # not be a good python at all and the test would pass for the wrong reason
    good = good_dir / "python3"
    good.write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
    good.chmod(0o755)
    probe = subprocess.run([str(good), "-c", "import pytest"],
                           capture_output=True)
    assert probe.returncode == 0, "the good python on PATH has no pytest"
    env = dict(os.environ, CANFAIL_PYTHON=bare,
               PATH=str(good_dir) + ":/usr/bin:/bin")
    out = subprocess.run([str(WRAPPER)], capture_output=True, text=True,
                         env=env, cwd=str(ROOT))
    assert out.returncode == 2, (out.returncode, out.stdout, out.stderr)
    assert "could not be failed" not in out.stdout, out.stdout
    assert "CANFAIL_PYTHON" in out.stderr, out.stderr
