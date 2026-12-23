"""The privacy scanner does not carry the values it hunts for.

The first version hardcoded the owner's number, its spaced form and its base64
form in a regex, so the tool built to catch a leak was itself the leak: a
public branch whose tree carried all three. The values now come from a file
outside the repository, and this pins both halves of that: the script holds no
literal value, and a scan that cannot find its patterns fails instead of
reporting a clean result.

The first test reads the script's own source, so it catches a value coming back
by any route - a literal, a commented-out example, a docstring.
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
SCRIPT = os.path.join(BACKEND, "scripts", "history_scan.py")


def _source() -> str:
    with open(SCRIPT, encoding="utf-8") as f:
        return f.read()


def _env(tmp_path, patterns=None):
    env = dict(os.environ)
    env["HOME"] = str(tmp_path)
    env.pop("SOLUS_PRIVACY_PATTERNS", None)
    if patterns is not None:
        p = tmp_path / "patterns"
        p.write_text(patterns, encoding="utf-8")
        env["SOLUS_PRIVACY_PATTERNS"] = str(p)
    return env


def test_the_script_carries_no_digit_run_or_address():
    src = _source()
    assert not re.search(r"\d{7,}", src), "a long digit run is back in the scanner"
    for line in src.splitlines():
        assert not re.search(r"[\w.+-]+@[\w.-]+\.\w{2,}", line), (
            "an address is back in the scanner: %r" % line)


def test_a_scan_with_no_patterns_configured_fails_instead_of_passing(tmp_path):
    out = subprocess.run([sys.executable, SCRIPT], capture_output=True,
                         text=True, env=_env(tmp_path))
    assert out.returncode == 2, (out.returncode, out.stdout, out.stderr)
    assert "not a pass" in out.stderr, out.stderr


def test_an_empty_pattern_file_is_not_a_clean_result(tmp_path):
    out = subprocess.run([sys.executable, SCRIPT], capture_output=True,
                         text=True, env=_env(tmp_path, "# nothing here\n"))
    assert out.returncode == 2, (out.returncode, out.stdout, out.stderr)
    assert "not a pass" in out.stderr, out.stderr


def test_a_pattern_from_the_file_finds_the_value_in_a_blob(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "note.txt").write_text("a line with ZZPROBEVALUE9 in it\n",
                                   encoding="utf-8")
    for cmd in (["git", "init", "-q"],
                ["git", "add", "note.txt"],
                ["git", "-c", "user.name=t", "-c", "user.email=t@t",
                 "commit", "-qm", "one"]):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True)
    env = _env(tmp_path, "probe = re:ZZPROBEVALUE9\n")
    out = subprocess.run([sys.executable, SCRIPT], capture_output=True,
                         text=True, cwd=repo, env=env)
    assert out.returncode == 1, (out.returncode, out.stdout, out.stderr)
    assert "probe" in out.stdout, out.stdout
