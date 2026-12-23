"""The README's path, proven end to end and timed: install, health, and one
answer, each executed for real where this box allows it, with the steps that
need a host marked as not executed rather than implied.

The whole run is scripts/quickstart.py, which is what the README tells him to
run. This test runs it and holds it to its word.
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "quickstart.py")
README = os.path.join(ROOT, "README.md")
INSTALL = os.path.join(ROOT, "deploy", "install.sh")


@pytest.fixture(scope="module")
def run():
    r = subprocess.run([sys.executable, SCRIPT, "--json"], capture_output=True,
                       text=True, timeout=600, cwd=ROOT)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return json.loads(r.stdout)


def _step(run, name):
    for s in run["steps"]:
        if s["step"] == name:
            return s
    raise AssertionError(f"no {name} step in {[s['step'] for s in run['steps']]}")


def test_the_install_step_ran_the_real_script(run):
    s = _step(run, "install")
    assert s["state"] == "ok"
    assert s["seconds"] is not None and s["seconds"] >= 0
    # the systemctl calls the install made are evidence, not assumption
    assert "enable stick" in s["systemctl"]
    assert "restart stick" in s["systemctl"]
    # and it says what it could not do here
    assert "no init" in s["note"]


def test_health_answers_with_the_version(run):
    s = _step(run, "health")
    assert s["state"] == "ok"
    assert s["seconds"] > 0
    assert s["detail"].startswith("version:")


def test_one_answer_comes_back_and_the_model_is_marked_mocked(run):
    s = _step(run, "answer")
    assert s["state"] == "ok"
    assert s["detail"]                     # the reply text itself
    assert s["model"] == "mocked"
    assert "no model key" in s["note"]      # said, not implied


def test_the_total_to_first_answer_is_a_number(run):
    assert run["to_first_answer_s"] > 0
    assert run["total_s"] >= run["to_first_answer_s"]
    for name in ("install", "health", "answer"):
        assert _step(run, name)["seconds"] is not None


def test_every_failure_a_fresh_box_hits_is_recorded_with_its_fix(run):
    cases = {c["case"]: c for c in _step(run, "failures")["cases"]}
    want = ["no model key", "no bot token",
            "a second instance on the same data dir",
            "the app api port already in use",
            "a box too small for the browser"]
    assert list(cases) == want
    for name, c in cases.items():
        assert c["prints"], f"{name} printed nothing"
        assert c["fix"], f"{name} has no fix"
    # each printed line is the real one, not a paraphrase
    assert "no provider has its key" in cases["no model key"]["prints"]
    assert "STICK_TG_TOKEN" in cases["no bot token"]["prints"]
    assert "already holds" in cases["a second instance on the same data dir"][
        "prints"]
    assert "reachable" in cases["the app api port already in use"]["prints"]
    assert "= 0" in cases["a box too small for the browser"]["prints"]


def test_the_readme_points_at_the_script_that_was_run():
    text = open(README, encoding="utf-8").read()
    assert "scripts/quickstart.py" in text


def test_the_commands_the_readme_shows_exist_on_a_box():
    """Every stick-ctl mode the README names is one the install writes."""
    ctl = open(INSTALL, encoding="utf-8").read()
    text = open(README, encoding="utf-8").read()
    for mode in ("health", "budget", "version", "whats-new", "logs"):
        assert f"sudo stick-ctl {mode}" in text, f"README does not show {mode}"
        assert f"  {mode})" in ctl or f"{mode}) " in ctl, \
            f"stick-ctl has no {mode} mode"


def test_stick_ctl_changes_into_the_directory_the_package_is_in():
    """Every mode goes through `python -m stick`, and the package is not
    installed into the venv, so from any other directory the command dies
    with "No module named solus". That is what the README tells him to run,
    so the ctl script must change into the backend before it starts python.
    """
    ctl = open(INSTALL, encoding="utf-8").read()
    body = ctl.split('cat > "$BIN_DIR/stick-ctl"', 1)[1].split("\nSH\n", 1)[0]
    # the comments explain why, so they are not part of what runs
    code = "\n".join(ln for ln in body.splitlines()
                     if not ln.lstrip().startswith("#"))
    assert "cd /opt/stick/backend" in code, code[:600]
    assert code.index("cd /opt/stick/backend") < code.index("-m stick"), code[:600]
