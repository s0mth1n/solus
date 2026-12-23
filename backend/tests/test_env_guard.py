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

from stick import envcheck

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
    exists for, and the one a short venv produces.

    Both names are derived from the interpreter at run time, not written down:
    naming a real package made this test depend on the host, and it was green
    where it was written and red where it landed because that box happened to
    have the package installed. One name is demonstrably present, one cannot
    exist, and the assertion is that the guard separates them.
    """
    import importlib.metadata as md

    absent = "solus-env-guard-absent-probe"
    have = sorted({d.metadata["Name"] for d in md.distributions()
                   if d.metadata["Name"]})
    wanted = ([have[0]] if have else []) + [absent]
    gone = envcheck.missing(sys.executable, wanted)
    assert gone == [absent], (wanted, gone)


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


def test_a_complete_environment_says_nothing(tmp_path, capsys):
    """Silent and zero, measured rather than "one of two answers". The
    requirements file names only packages this interpreter demonstrably has,
    so the assertion does not depend on the host."""
    import importlib.metadata as md

    have = sorted({d.metadata["Name"] for d in md.distributions()
                   if d.metadata["Name"]})
    req = tmp_path / "requirements.txt"
    req.write_text("\n".join(have[:5]) + "\n" if have else "")
    rc = envcheck.main(["-", str(req), sys.executable])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert out == "", out
    assert envcheck.sentence([], 41) == ""


def test_a_short_environment_fails_and_names_them(tmp_path, capsys):
    """The other direction, with a name that cannot exist."""
    req = tmp_path / "requirements.txt"
    req.write_text("solus-env-guard-absent-probe\n")
    rc = envcheck.main(["-", str(req), sys.executable])
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "this install is missing 1 of 1 declared packages" in out, out
    assert "solus-env-guard-absent-probe" in out, out


def _env_guard_function():
    """The real env_guard() out of install.sh, so the test runs the code the
    install runs instead of asserting on how the file is worded."""
    text = open(SCRIPT).read()
    start = text.index("env_guard() {")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


def _fake_prefix(tmp_path, with_pyvenv, absent_package):
    prefix = tmp_path / "opt" / "solus"
    (prefix / "venv" / "bin").mkdir(parents=True)
    (prefix / "backend").symlink_to(HERE)
    py = prefix / "venv" / "bin" / "python"
    py.write_text("#!/bin/sh\nexec %s \"$@\"\n" % sys.executable)
    py.chmod(0o755)
    if with_pyvenv:
        (prefix / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    req = prefix / "backend" / "req-test.txt"
    req.write_text(absent_package + "\n")
    return prefix, req


def test_a_test_root_is_skipped_and_a_real_venv_is_judged(tmp_path):
    """Behavioural, not a string ordering: run the install's own env_guard
    with a prefix that has no pyvenv.cfg and with one that has."""
    fn = _env_guard_function()

    bare, bare_req = _fake_prefix(tmp_path / "bare", False,
                                  "solus-env-guard-absent-probe")
    r = subprocess.run(["bash", "-c", fn + '\nenv_guard "$1" "$2"', "_",
                        str(bare), str(bare_req)], capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "not judged" in r.stdout, r.stdout

    real, real_req = _fake_prefix(tmp_path / "real", True,
                                  "solus-env-guard-absent-probe")
    r = subprocess.run(["bash", "-c", fn + '\nenv_guard "$1" "$2"', "_",
                        str(real), str(real_req)], capture_output=True, text=True)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "missing 1 of 1 declared packages" in r.stdout, r.stdout


def test_the_install_runs_it_after_the_venv_is_built():
    text = open(SCRIPT).read()
    assert "env_guard() {" in text, "the install has no environment guard"
    # the CALL, after the pip step: the function's own definition sits near
    # the top of the file with the other helpers, which says nothing about
    # when it runs
    pip_at = text.index("pip_install()")
    call_at = text.index('env_guard "$PREFIX"')
    assert call_at > pip_at, "the guard runs before the venv is built"
    fast_at = text.index('STICK_TEST_FAST:-0}" = "1"')
    assert fast_at < pip_at, "the fast path no longer comes first"


def test_a_test_root_is_not_judged():
    """A test root symlinks the system python into venv/bin and installs
    nothing. Judging that as a short environment would fail every test root
    for a condition it is not, so the guard asks for the one file a real venv
    always has."""
    text = open(SCRIPT).read()
    assert "pyvenv.cfg" in text, "the guard judges test roots too"
    guard_at = text.index("-m stick.envcheck")
    cfg_at = text.index("pyvenv.cfg")
    assert cfg_at < guard_at, "the venv check comes after the guard runs"
