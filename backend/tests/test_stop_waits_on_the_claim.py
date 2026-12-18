"""A stop that has something to wait for (main 12-19).

The unit stops with SIGTERM and a thirty-second grace; nothing asks whether the
store is mid-write and nothing waits for the directory to go quiet. `solus
--stop` does: it asks the pid to stop, then waits on the claim - the thing that
says whether anything still holds the data dir - and refuses to report success
when it never comes free.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus.store import Store

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CONFIG = """\
deployment: "test"
telegram:
  enabled: false
services:
  app_api: true
providers:
  - name: p1
    base_url: http://127.0.0.1:9/v1
    api_key_env: STOP_TEST_KEY
    model: m1
paths:
  data: {data}
"""


def _cfg(tmp_path):
    data = tmp_path / "data"
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG.format(data=data))
    return str(cfg), str(data)


def _stop(cfg, secs):
    return subprocess.run(
        [sys.executable, "-m", "solus", "--stop", cfg, "--timeout", str(secs)],
        cwd=_HERE, capture_output=True, text=True, timeout=60,
        env=dict(os.environ, PYTHONPATH=_HERE, STOP_TEST_KEY="sk-test"))


def test_a_held_directory_is_never_reported_as_stopped(tmp_path):
    cfg, data = _cfg(tmp_path)
    holder = Store(data)
    try:
        out = _stop(cfg, 1)
        text = out.stdout + out.stderr
        assert out.returncode == 1, text
        assert "still holds" in text, text
        assert "Nothing was killed" in text, text
    finally:
        holder.close()


def test_a_free_directory_is_reported_stopped(tmp_path):
    cfg, data = _cfg(tmp_path)
    st = Store(data)
    st.remember("fact", "the store is opened once and closed cleanly")
    st.close()
    out = _stop(cfg, 3)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "free after" in out.stdout, out.stdout
