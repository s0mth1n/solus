"""The project was called solus until 12-22; an install from before then keeps working.

Its env file has SOLUS_* names, its unit runs `python -m solus`, and a script
of his may import solus.something. Each of those still reaches stick.
"""
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import stick

BACKEND = Path(__file__).resolve().parents[1]


def test_an_old_setting_is_read_under_its_new_name():
    env = {"SOLUS_DATA_DIR": "/old"}
    assert stick.carry_old_env(env) == ["STICK_DATA_DIR"]
    assert env["STICK_DATA_DIR"] == "/old"


def test_a_new_setting_wins_over_the_old_one():
    env = {"SOLUS_DATA_DIR": "/old", "STICK_DATA_DIR": "/new"}
    assert stick.carry_old_env(env) == []
    assert env["STICK_DATA_DIR"] == "/new"


def test_the_old_setting_reaches_a_started_process():
    env = dict(os.environ, SOLUS_SOME_SETTING="kept")
    env.pop("STICK_SOME_SETTING", None)
    out = subprocess.run(
        [sys.executable, "-c",
         "import os, stick; print(os.environ.get('STICK_SOME_SETTING'))"],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "kept", out.stderr


def test_an_old_import_is_the_same_module():
    import solus.agent
    import stick.agent
    assert solus.agent is stick.agent
    assert solus.agent.Stick is stick.agent.Stick


def test_python_dash_m_solus_still_starts_the_agent():
    old = subprocess.run([sys.executable, "-m", "solus", "--version"],
                         cwd=BACKEND, capture_output=True, text=True, timeout=60)
    new = subprocess.run([sys.executable, "-m", "stick", "--version"],
                         cwd=BACKEND, capture_output=True, text=True, timeout=60)
    assert old.returncode == 0 and new.returncode == 0, old.stderr + new.stderr
    assert old.stdout == new.stdout


def test_the_package_is_named_stick_agent():
    meta = tomllib.loads((BACKEND / "pyproject.toml").read_text())
    assert meta["project"]["name"] == "stick-agent"
    assert meta["tool"]["setuptools"]["packages"] == ["stick"]
