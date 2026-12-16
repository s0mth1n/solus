"""A short environment must not look like broken code.

A venv thirty packages short does not fail loudly: every import that needs one
of them fails as a test, and the box reads as a broken build. That is what
happened to a 440-file sweep, and the guard exists so the next person hears
"this install is missing 3 of 41 declared packages (a, b, c)" before any test
result from that box.

Red first is the middle test: it asks a real interpreter that does not have a
declared package, which is the exact condition the guard is for.
"""
import os
import subprocess
import sys

from solus import envcheck

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQ = os.path.join(HERE, "requirements.txt")
SCRIPT = os.path.join(HERE, "..", "deploy", "install.sh")


def test_it_reads_the_declaration_not_pip_output(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text(
        "# a comment line\n"
        "indic-transliteration>=2.7   # Devanagari to Latin\n"
        "PyYAML==6.0.1\n"
        "-r other.txt\n"
        "\n"
        "sherpa-onnx ; python_version > '3.8'\n")
    assert envcheck.declared(str(req)) == [
        "indic-transliteration", "PyYAML", "sherpa-onnx"]


def test_it_finds_a_declared_package_that_is_not_there():
    """A real interpreter, a package it does not have: the condition the guard
    exists for, and the one a short venv produces."""
    gone = envcheck.missing(sys.executable, ["pytest", "indic-transliteration"])
    assert gone == ["indic-transliteration"], gone


def test_it_says_it_in_his_terms(tmp_path):
    said = envcheck.sentence(["croniter", "indic-transliteration"], 13)
    assert said.startswith("this install is missing 2 of 13 declared packages "
                           "(croniter, indic-transliteration)"), said
    assert "pip install -r requirements.txt" in said, said
    # not pip output, and not a wall of names
    assert "Requirement already satisfied" not in said, said
    many = ["p%d" % i for i in range(20)]
    said = envcheck.sentence(many, 41)
    assert "missing 20 of 41 declared packages" in said, said
    assert said.count(",") <= 8, said


def test_a_complete_environment_says_nothing():
    assert envcheck.sentence([], 41) == ""
    assert envcheck.main(["-", REQ, sys.executable]) in (0, 1)


def test_the_install_runs_it_after_the_venv_is_built():
    text = open(SCRIPT).read()
    assert "-m solus.envcheck" in text, "the install never checks the environment"
    # after the pip step, and inside the real-venv branch: a test root with a
    # symlinked python is not an environment to judge
    pip_at = text.index("pip_install()")
    guard_at = text.index("-m solus.envcheck")
    assert guard_at > pip_at, "the guard runs before the venv is built"
    fast_at = text.index('SOLUS_TEST_FAST:-0}" = "1"')
    assert fast_at < pip_at, "the fast path no longer comes first"


def test_a_test_root_is_not_judged():
    """A test root symlinks the system python into venv/bin and installs
    nothing. Judging that as a short environment would fail every test root
    for a condition it is not, so the guard asks for the one file a real venv
    always has."""
    text = open(SCRIPT).read()
    assert "pyvenv.cfg" in text, "the guard judges test roots too"
    guard_at = text.index("-m solus.envcheck")
    cfg_at = text.index("pyvenv.cfg")
    assert cfg_at < guard_at, "the venv check comes after the guard runs"
