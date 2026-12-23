"""The embedded agent (the phone app) holds the data dir while it runs and
gives it back when it stops (B12, 12-19).

The phone showed two "boot" events 22s apart on a relaunch. The backend half of
that question is whether a second agent can ever run on the same data dir, and
whether a stopped one lets the next start in. Two properties, both measured:

- while the embedded agent runs, a second process cannot take the directory;
- when it stops, the stop is clean and the directory is free again.

The second one was broken. acquire_lock() returns the dirlock token (a dict)
since the claim moved to the Store, and embed's finally still called
os.close() on it, as it did when acquire_lock returned a bare fd. Every clean
stop on the phone ended in "TypeError: 'dict' object cannot be interpreted as
an integer" as the run's error, and the claim was never released, so the
directory read "held" with no agent running in it.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import dirlock

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cfg(tmp_path):
    p = tmp_path / "solus.json"
    p.write_text(json.dumps({
        "telegram": {"enabled": True, "token_env": "STICK_T_EMBLK",
                     "allowed_users": [1]},
        "providers": [{"name": "p", "base_url": "http://127.0.0.1:1/v1",
                       "api_key_env": "STICK_K_EMBLK", "model": "m"}],
        "paths": {"data": str(tmp_path / "d")},
        "env": {"STICK_K_EMBLK": "key-from-app", "STICK_T_EMBLK": "tok"}}))
    return str(p), str(tmp_path / "d")


def _claim_in_another_process(data_dir):
    """Try to take the directory the way a second agent would."""
    code = ("import sys; sys.path.insert(0, %r)\n" % _HERE
            + "from stick import dirlock\n"
            + "try:\n"
            + "    dirlock.claim(%r, exclusive=True)\n" % data_dir
            + "except dirlock.StoreBusy as e:\n"
            + "    print('BUSY', e); sys.exit(3)\n"
            + "print('GOT')\n")
    return subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, timeout=60)


def test_embed_holds_the_dir_while_running_and_frees_it_on_stop(
        tmp_path, monkeypatch):
    from stick import embed, telegram

    class TG:
        def __init__(self, *a, **k):
            pass

        async def setup(self):
            pass

        async def close(self):
            pass

    monkeypatch.setattr(telegram, "Telegram", TG)
    if embed.status()["running"]:       # a run left by an earlier test
        embed.stop()
    cfg, data = _cfg(tmp_path)
    st = embed.start(cfg)
    try:
        assert st["running"] and not st["error"], st
        # a second agent on the same data dir is refused, whoever starts it
        second = _claim_in_another_process(data)
        assert second.returncode == 3, (second.stdout, second.stderr)
        assert "refusing to start" in second.stdout, second.stdout
        assert dirlock.state(data) == "held"
    finally:
        st = embed.stop()
    # the stop is clean: no error left behind for the app to show
    assert not st["running"], st
    assert not st["error"], st
    # and the directory is given back: nothing in this process still holds
    # it, and the next agent (another process here) gets in
    assert os.path.realpath(data) not in dirlock._registry, dirlock._registry
    assert dirlock.state(data) == "free"
    third = _claim_in_another_process(data)
    assert third.returncode == 0 and "GOT" in third.stdout, (
        third.stdout, third.stderr)


def test_the_boot_line_names_the_process_that_booted(tmp_path):
    """Two boots 22s apart can be one process restarted from the app's own
    Restart button (prev_exit clean, same pid) or a new process after Android
    killed the old one (prev_exit killed, new pid). The log could not tell the
    two apart because the boot line carried no pid; now it does, so a phone
    retest answers B12 from the log alone (12-19)."""
    sys.path.insert(0, os.path.dirname(__file__))
    from test_core import make_app, run
    app, srv = make_app(tmp_path, [])
    try:
        run(app._boot_recovery())
        boots = [json.loads(line) for line in open(app._log_path)
                 if '"event": "boot"' in line]
        assert boots, "no boot line"
        assert boots[-1].get("pid") == os.getpid(), boots[-1]
    finally:
        srv.stop()
