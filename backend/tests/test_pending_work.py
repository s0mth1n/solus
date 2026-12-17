"""An ask that no model could answer is worked later, not just acknowledged.

COMPARISON copy candidates: Palui docs/rfc/flows.md keeps a run queue with
wake_at, a leased claim (lease_until, guarded update) and a recover-on-start,
and their reason is the one that matters - a held ask that is never re-run is
the failure a queue exists to prevent. Sokratos retries 500/503 inside its
client and keeps no queue; Palui is the one with the mechanism, and this is
their shape over our store.
"""
import asyncio
import time

from solus.store import Store


def test_a_held_ask_is_claimed_once(tmp_path):
    st = Store(str(tmp_path))
    wid = st.pending_work_add("what did I say about the boiler", 7)
    first = st.pending_work_claim(time.time())
    assert first and first["id"] == wid
    # the lease is the guard: a second beat cannot take the same ask
    assert st.pending_work_claim(time.time()) is None


def test_the_same_ask_twice_is_one_row(tmp_path):
    st = Store(str(tmp_path))
    a = st.pending_work_add("same words", 1)
    b = st.pending_work_add("same   words", 2)
    assert a == b and st.pending_work_count() == 1


def test_a_failure_backs_off_and_gives_up_at_the_cap(tmp_path):
    st = Store(str(tmp_path))
    wid = st.pending_work_add("will not answer")
    assert st.pending_work_fail(wid, "down") == "queued"
    row = st.db.execute("SELECT next_at, tries FROM pending_work WHERE id=?",
                        (wid,)).fetchone()
    assert row["next_at"] > time.time()      # not due immediately
    st.db.execute("UPDATE pending_work SET tries=? WHERE id=?",
                  (Store.PENDING_MAX_TRIES, wid))
    st.db.commit()
    assert st.pending_work_fail(wid, "down") == "failed"


def test_an_expired_lease_is_recovered(tmp_path):
    st = Store(str(tmp_path))
    st.pending_work_add("crashed mid-claim")
    assert st.pending_work_claim(time.time()) is not None
    # the process died: the lease is still held until it expires
    assert st.pending_work_claim(time.time() + 5) is None
    assert st.pending_work_recover(time.time() + 999) == 1
    assert st.pending_work_claim(time.time() + 1000) is not None


def test_the_offline_refusal_writes_a_pending_row(tmp_path):
    from solus import offline
    st = Store(str(tmp_path))

    class _App:
        store = st

        class cfg:
            providers = []
    line = offline.refusal(_App(), "book the train for friday")
    assert "cannot answer" in line
    assert st.pending_work_count() == 1, st.pending_work_count()


def test_the_heartbeat_drains_one_ask(tmp_path):
    """The wiring: the beat claims and re-runs the ask, and marks it done."""
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "here is the answer"}]})
    ran = []

    async def fake_turn(text, photo=None, reply_to=None, _queue=True):
        ran.append(text)
    app._front_turn = fake_turn
    app._in_quiet_hours = lambda: False
    wid = app.store.pending_work_add("what about the boiler", 3)
    asyncio.run(app._drain_pending_work())
    srv.stop()
    assert ran == ["what about the boiler"], ran
    row = app.store.db.execute("SELECT status FROM pending_work WHERE id=?",
                               (wid,)).fetchone()
    assert row["status"] == "done", dict(row)


def test_the_beat_calls_the_drain(tmp_path):
    """The edge the first wiring test missed: _drain_pending_work exists and
    works, but nothing calls it unless the beat does. Driving the drain
    directly proved the function and not the wiring - the same trap as a
    budget test that measures a string no turn sends."""
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app._in_quiet_hours = lambda: False
    called = []

    async def fake_drain():
        called.append(True)
    app._drain_pending_work = fake_drain

    async def fake_review(*a, **k):
        return ""
    app._heartbeat_review = fake_review
    try:
        asyncio.run(asyncio.wait_for(app._heartbeat_once(), timeout=20))
    except Exception:
        pass
    srv.stop()
    assert called, "the beat never drained the pending work"
