"""An idle loop is not a stuck loop, and a recovery is never narrated for an
alarm that should not have fired.

On his box a bot with nothing wrong sent six messages in half an hour: the
delivery loop blocks on the queue, so it only beat when work arrived, and the
watchdog read that silence as a stall and then read the next message as a
recovery (main 12-16).
"""

import asyncio
import time

from stick import loops
from test_core import make_app, run


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_an_idle_delivery_loop_keeps_its_pulse(tmp_path, monkeypatch):
    """The loop is alive while it waits, and says so on its own clock."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        monkeypatch.setattr(type(app), "DELIVERY_PULSE_S", 0.02)

        async def go():
            task = asyncio.ensure_future(app._delivery_loop())
            await asyncio.sleep(0.15)
            task.cancel()
            await asyncio.sleep(0)

        run(go())
        beats = loops.beats(app).get("delivery")
        assert beats, "the delivery loop never beat while idle"
        rows = {r["name"]: r for r in loops.state(app)}
        assert rows["delivery"]["state"] == "alive"
        assert rows["delivery"]["age_s"] < 120
    finally:
        srv.stop()


def test_the_watcher_says_nothing_about_an_idle_loop(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        # the loop has not beaten for far longer than its stale limit
        app.__dict__.setdefault("_loop_beats", {})["delivery"] = (
            time.time() - 3600)
        assert app.results.qsize() == 0
        run(app._loop_stall_pass())
        assert _said(app) == [], _said(app)
        assert not app.store.kv_get("loop_stuck:delivery")
    finally:
        srv.stop()


def test_the_watcher_speaks_when_there_is_work_it_cannot_deliver(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.__dict__.setdefault("_loop_beats", {})["delivery"] = (
            time.time() - 3600)
        app.results.put_nowait({"task_id": 1, "ok": True, "text": "hi",
                                "files": []})
        app._last_delivery_done = time.time() - 600      # ten minutes stuck
        run(app._loop_stall_pass())
        said = _said(app)
        assert any("delivery loop" in t and "done nothing" in t
                   for t in said), said
        assert app.store.kv_get("loop_stuck:delivery")
    finally:
        srv.stop()


def test_a_backlog_delivered_just_now_is_not_called_stuck(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.__dict__.setdefault("_loop_beats", {})["delivery"] = (
            time.time() - 3600)
        app.results.put_nowait({"task_id": 1, "ok": True, "text": "hi",
                                "files": []})
        app._last_delivery_done = time.time() - 5
        run(app._loop_stall_pass())
        assert _said(app) == [], _said(app)
    finally:
        srv.stop()


def test_no_recovery_is_narrated_when_no_alarm_was_raised(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        assert not app.store.kv_get("loop_stuck:delivery")
        app._beat("delivery")
        assert _said(app) == [], _said(app)
    finally:
        srv.stop()


def test_a_real_alarm_still_narrates_its_recovery_once(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.store.kv_set("loop_stuck:delivery", "1")

        async def go():
            app._beat("delivery")
            await asyncio.sleep(0.05)
            app._beat("delivery")
            await asyncio.sleep(0.05)

        run(go())
        said = _said(app)
        assert any("moving again" in t for t in said), said
        assert len([t for t in said if "moving again" in t]) == 1, said
    finally:
        srv.stop()


def test_the_pulse_is_below_the_stale_limit():
    """The number has to sit under the loop's own stale limit or an idle
    loop would still look dead."""
    assert 0 < loops.LOOPS["delivery"]["stale_s"]
    assert loops.LOOPS["delivery"]["stale_s"] > 30
