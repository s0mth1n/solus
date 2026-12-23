"""R2: a reminder correction replaces the superseded schedule row in
the same commit (never both live); /stop cancels approval-parked turns."""
import asyncio
import time

from test_core import make_app, run
from stick.store import Store


def test_correction_leaves_exactly_one_live(tmp_path):
    st = Store(str(tmp_path))
    t1 = time.time() + 3600
    st.schedule_replace(None, t1, "call suresh")
    sid2, cancelled = st.schedule_replace(None, t1 + 3600, "call suresh")
    assert len(cancelled) == 1
    rows = st.db.execute(
        "SELECT id, active, next_due FROM schedules").fetchall()
    live = [r for r in rows if r["active"] == 1]
    assert len(live) == 1 and live[0]["id"] == sid2
    assert abs(live[0]["next_due"] - (t1 + 3600)) < 1


def test_containment_both_directions(tmp_path):
    st = Store(str(tmp_path))
    t1 = time.time() + 3600
    st.schedule_replace(None, t1, "call suresh")
    sid2, cancelled = st.schedule_replace(
        None, t1 + 3600, "call suresh about the rent")
    assert len(cancelled) == 1          # wider wording replaces too
    live = st.db.execute(
        "SELECT id FROM schedules WHERE active=1").fetchall()
    assert [r["id"] for r in live] == [sid2]


def test_distinct_subjects_stay_live(tmp_path):
    st = Store(str(tmp_path))
    t1 = time.time() + 3600
    st.schedule_replace(None, t1, "call suresh")
    _, cancelled = st.schedule_replace(None, t1 + 3600, "water the plants")
    assert cancelled == []
    assert st.schedule_count_active() == 2


def test_recurring_never_auto_cancelled(tmp_path):
    st = Store(str(tmp_path))
    t1 = time.time() + 3600
    st.schedule_add(86400, t1, "call suresh")          # recurring
    _, cancelled = st.schedule_replace(None, t1 + 3600, "call suresh")
    assert cancelled == []
    assert st.schedule_count_active() == 2


def test_agent_correction_reports_the_move(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.schedule_from_text("tomorrow 6pm", "call suresh")
    out = app.schedule_from_text("tomorrow 7pm", "call suresh")
    assert "cancelled" in out
    rows = app.store.db.execute("SELECT active FROM schedules").fetchall()
    assert sum(r["active"] for r in rows) == 1
    srv.stop()


def test_stop_cancels_parked_approval_turn(tmp_path):
    """The stop-path leak: a turn parked on an approval card used to
    survive /stop and emit later. Now stop_all cancels it and the card
    closes."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def stub(text, photo_id, reply_to, _queue=True):
        await app._ask_request("create the daily stretch schedule")
        app.tg.sent.append(("text", "SHOULD-NOT-APPEAR"))
    app._front_turn_inner = stub

    async def go():
        turn = asyncio.ensure_future(
            app._front_turn_body("remind me to stretch daily", None, 7))
        for _ in range(200):                       # wait for the card
            if app.pending_approvals:
                break
            await asyncio.sleep(0.05)
        assert app.pending_approvals
        n = await app.stop_all()
        assert n >= 1
        await asyncio.wait_for(turn, timeout=10)
    try:
        run(go())
    except asyncio.CancelledError:
        pass
    assert app.pending_approvals == {}             # slot freed
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert not any("SHOULD-NOT-APPEAR" in t for t in texts)
    srv.stop()
