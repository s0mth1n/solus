"""The project was called solus until 12-22; an install from before then keeps working.

Its unit runs `python -m solus` and a script of his may import
solus.something. Both still reach stick. Its STICK_* settings, paths and database move with
the installer (tests/test_the_server_moves_to_stick.py).
"""
import subprocess
import sys
import tomllib
from pathlib import Path

import stick

BACKEND = Path(__file__).resolve().parents[1]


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
