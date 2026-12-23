"""A park is recorded, said and woken - including across a restart (12-20).

Measured on main 9255af73 before this file existed: one provider answering
429 parks the turn, says its line and starts a retry, and *all* of that lives
in the process. The turn row is closed before the park branch runs, no record
of the wait is written anywhere, and a restart on the same data dir says
nothing at all. What he is left with is the sleeping reaction on his message
and no answer that will ever come.

So the park now leaves a record (PARK_KV) naming the ask, the reason and the
time the next attempt is due; boot speaks for a record the last process left
behind and re-arms it; the 20s sweep wakes one whose retry is not in hand any
more; and every end of the retry closes the record, so a park that answered is
never woken twice.
"""
import asyncio
import json
import time

import stick.agent as A
from stick import reacts
from test_core import make_app, run


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _records(app):
    return json.loads(app.store.kv_get(A.PARK_KV, "") or "[]")


def _quota_script():
    return {"front": [{"status": 429, "headers": {"Retry-After": "60"}}]}


def test_a_park_leaves_a_record_naming_the_ask_and_the_reason(
        tmp_path, monkeypatch):
    """The reaction is a promise; the record is what can keep it."""
    monkeypatch.setattr(A, "finite_wait", lambda _w: 0)
    app, srv = make_app(tmp_path, _quota_script())
    try:
        run(app.handle({"text": "hello there", "message_id": 7}))
        recs = _records(app)
        assert len(recs) == 1, recs
        rec = recs[0]
        assert rec["text"] == "hello there", rec
        assert rec["message_id"] == 7, rec
        assert rec["due"] > time.time(), rec
        assert "rate-limited" in rec["reason"], rec
        # and the line he got says which of the two facts it was
        said = _texts(app)
        assert any("rate-limited" in t for t in said), said
        assert (7, reacts.QUEUED[0]) in app.tg.reacts, app.tg.reacts
    finally:
        srv.stop()


def test_a_park_that_outlived_the_process_is_said_and_answered(tmp_path,
                                                               monkeypatch):
    """The wait elapses while the box is down: boot says so, and it answers.

    The first process parks and exits with the record on disk - which is the
    shape that used to be a silent dead end. The second process boots with the
    models back and the wait already over: it must say what it inherited and
    then run the ask, and the record must go when the answer lands.
    """
    monkeypatch.setattr(A, "finite_wait", lambda _w: 0)
    app, srv = make_app(tmp_path, _quota_script())
    try:
        run(app.handle({"text": "hello there", "message_id": 7}))
        assert _records(app), "no park was recorded to survive"
        # the wait has passed by the time the next process starts
        recs = _records(app)
        recs[0]["due"] = time.time() - 1
        app.store.kv_set(A.PARK_KV, json.dumps(recs))
    finally:
        srv.stop()

    app2, srv2 = make_app(tmp_path, {"front": [{"content": "hi there"}]})
    try:
        async def go():
            await app2._boot_recovery()
            said = _texts(app2)
            assert any("restarted" in t and "hello there" in t for t in said), \
                said
            for _ in range(200):
                if any("hi there" in t for t in _texts(app2)):
                    break
                await asyncio.sleep(0.05)
            assert any("hi there" in t for t in _texts(app2)), _texts(app2)
        run(asyncio.wait_for(go(), 30))
        assert _records(app2) == [], _records(app2)
    finally:
        srv2.stop()


def test_a_park_still_waiting_at_boot_says_the_reason_and_the_wait(
        tmp_path, monkeypatch):
    """A restart inside the wait: he is told it is still waiting, and why."""
    monkeypatch.setattr(A, "finite_wait", lambda _w: 0)
    app, srv = make_app(tmp_path, _quota_script())
    try:
        run(app.handle({"text": "hello there", "message_id": 7}))
    finally:
        srv.stop()

    app2, srv2 = make_app(tmp_path, {"front": [{"content": "hi there"}]})
    try:
        async def go():
            await app2._boot_recovery()
            said = _texts(app2)
            line = next((t for t in said if "restarted" in t), "")
            assert line, said
            # the reason it parked travels with the line
            assert "rate-limited" in line, line
            # and the retry it re-armed is in hand, not lost
            assert app2._park_tasks, app2._park_tasks
        run(asyncio.wait_for(go(), 30))
    finally:
        srv2.stop()


def test_the_sweep_wakes_a_park_nothing_is_holding(tmp_path):
    """The retry died with the task; the record is what remembers it."""
    app, srv = make_app(tmp_path, {"front": [{"content": "hi there"}]})
    try:
        app.store.kv_set(A.PARK_KV, json.dumps([{
            "id": "pdead", "text": "hello there", "photo_id": "",
            "message_id": 7, "reason": "every model is rate-limited",
            "parked_at": time.time() - 120, "due": time.time() - 60,
            "tries": 1, "boots": 0}]))

        async def go():
            await app._silence_pass()
            for _ in range(200):
                if any("hi there" in t for t in _texts(app)):
                    break
                await asyncio.sleep(0.05)
            assert any("hi there" in t for t in _texts(app)), _texts(app)
        run(asyncio.wait_for(go(), 30))
        assert _records(app) == [], _records(app)
    finally:
        srv.stop()


def test_a_park_that_survives_every_boot_gives_up_out_loud(tmp_path):
    """Not a wait any more: one line that says it stopped, and no record."""
    app, srv = make_app(tmp_path, {"front": [{"content": "hi there"}]})
    try:
        app.store.kv_set(A.PARK_KV, json.dumps([{
            "id": "pstuck", "text": "hello there", "photo_id": "",
            "message_id": 7, "reason": "every model failed: bad API key",
            "parked_at": time.time() - 900, "due": time.time() + 600,
            "tries": 3, "boots": A.PARK_MAX_BOOTS}]))
        run(app._boot_recovery())
        said = _texts(app)
        assert any("kept restarting" in t for t in said), said
        assert _records(app) == [], _records(app)
    finally:
        srv.stop()


def test_every_park_left_behind_is_said_at_boot_not_only_the_newest(tmp_path):
    """Five waits left by the last process are five asks, and five lines.

    A cap on the lines here would leave the fourth and fifth to be woken by
    the sweep with no words at all, which is the silence this file is about.
    The number of them is bounded by PARK_MAX, so there is no unbounded drum
    to guard against: this pins that the bound is the only one.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "hi there"}]})
    try:
        asks = [f"ask number {n}" for n in range(1, A.PARK_MAX + 1)]
        app.store.kv_set(A.PARK_KV, json.dumps([
            {"id": f"p{n}", "text": ask, "photo_id": "", "message_id": n,
             "reason": "every model is rate-limited",
             "parked_at": time.time() - 60, "due": time.time() + 600,
             "tries": 1, "boots": 0}
            for n, ask in enumerate(asks, start=1)]))
        run(app._boot_recovery())
        said = _texts(app)
        for ask in asks:
            assert any(ask in t for t in said), (ask, said)
    finally:
        srv.stop()
