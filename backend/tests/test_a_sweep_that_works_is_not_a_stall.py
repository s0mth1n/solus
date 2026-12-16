"""A loop that sweeps successfully must not accumulate stall age (main 12-17).

Live, deployed head 8e67b839: acceptance dropped a file in the staging dir at
21:02:09, the sweep copied it into his folder at 21:02:16 (download_arrived
size=56, 0660), and 0.36 s later the watchdog traced
loop_stall_repeat loop=downloads age=420 since_last=2075 - seven of those since
the install, age climbing 240 to 450. The downloads loop never beat, so its
"age" was the process uptime, and it read as stalled forever after the first
quiet period. That is the counter behind message 120 ("still running but has
done nothing ... there is nothing for you to do"), which was false twice over.

Both directions are pinned here, because a detector fixed by making it never
fire is worse than one that fires wrongly.
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

from solus import agent as agentmod, downloads as dl, loops, shellrun  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _app(tmp_path, monkeypatch, copied):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(shellrun, "workspace_root", lambda: str(tmp_path))
    monkeypatch.setattr(dl, "sweep", lambda *a, **k: copied)
    return app, srv


def _stuck_names(app):
    return [r["name"] for r in loops.stuck(app)]


def test_a_working_sweep_beats_and_the_watchdog_stops_calling_it_stuck(
        tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch,
                    [{"name": "verifier-stall-repro.txt", "path": "/x",
                      "size": 56}])
    try:
        # the state on the box: up for ten minutes, no beat from this loop
        app.__dict__["_boot_ts"] = time.time() - 600
        app.__dict__.setdefault("_loop_beats", {}).pop("downloads", None)
        assert "downloads" in _stuck_names(app), (
            "the harness must start in the state the box was in")
        run(app._downloads_pass())
        beats = loops.beats(app)
        assert beats.get("downloads"), "a pass that ran must beat"
        assert "downloads" not in _stuck_names(app), (
            "a sweep that just copied a file is not a stalled loop")
    finally:
        srv.stop()


def test_a_downloads_loop_that_stops_turning_is_still_caught(
        tmp_path, monkeypatch):
    """The other direction: silence still has to read as stalled. The beat
    stops when the loop does, so an old beat is a dead loop."""
    app, srv = _app(tmp_path, monkeypatch, [])
    try:
        run(app._downloads_pass())
        assert "downloads" not in _stuck_names(app)
        # the loop dies: no more beats
        app.__dict__["_loop_beats"]["downloads"] = time.time() - 400
        assert "downloads" in _stuck_names(app), (
            "a loop that stopped turning must still be reported")
    finally:
        srv.stop()


def test_the_pass_says_how_much_it_found(tmp_path, monkeypatch):
    """Quiet and dead are different states, so a pass records what it found -
    in the trace, not in the idle flag the watchdog silences itself with."""
    app, srv = _app(tmp_path, monkeypatch, [])
    try:
        run(app._downloads_pass())
        rows = [r for r in _traces(app) if r.get("event") == "downloads_pass"]
        assert rows, "every pass says it ran"
        assert rows[-1].get("copied") == 0
    finally:
        srv.stop()


def _traces(app):
    import json
    out = []
    try:
        with open(app._log_path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out
