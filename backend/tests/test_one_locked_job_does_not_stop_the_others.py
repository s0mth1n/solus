"""VISION rule_74: one job being locked out does not stop the others.

"The report names which job is blocked and why, and the jobs that are not
blocked keep going." The naming half was pinned already
(test_dg2_fixes.py::test_sb1_blocked_job_names_the_missing_login); the other
half rested on each job holding its slot only while it runs, which nothing
tested. Here there is one slot, so a job that kept it after stopping on a
missing login would leave the next job waiting forever.
"""
import asyncio

from test_core import make_app, run

BLOCKED = "I can't get in without the HDFC bank login.\nSTATUS: BLOCKED"
DONE = "Your downloads folder is where the phone keeps saved files.\nSTATUS: DONE"


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _status(app, tid):
    row = app.store.task_get(tid)
    return row["status"] if row is not None else None


def _one_slot_app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": [
        {"content": BLOCKED}, {"content": DONE}], "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0
    # The done job's reply is the thing under test, not quiet hours. A job's
    # result is held from 23:00 to 07:00 by design (kind "task"), so run at
    # night this test waited for a reply that was rightly kept for the
    # morning and failed (full run, 12-23 at 23:36 his time). The agent's
    # clock is set to midday; its date is today's.
    _real = app._local_now
    app._local_now = lambda *a, **k: _real(*a, **k).replace(hour=12)
    app.n_workers = 1
    app.semaphore = asyncio.Semaphore(1)
    return app, srv


async def _run_both(app, a, b):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 40
    d = asyncio.ensure_future(app._delivery_loop())
    try:
        first = asyncio.ensure_future(app._worker(a, "hdfc statement",
            "log into my hdfc bank account and download last month's statement"))
        while not app.semaphore.locked() and loop.time() < deadline:
            await asyncio.sleep(0.01)       # A holds the one slot first
        second = asyncio.ensure_future(app._worker(b, "count downloads",
            "count the files in my downloads folder"))
        while loop.time() < deadline:
            if _status(app, a) == "blocked" and _status(app, b) == "done" \
                    and any("saved files" in t for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        for t in (first, second):
            if not t.done():
                t.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
    finally:
        d.cancel()


def test_a_blocked_job_frees_the_way_for_the_next(tmp_path):
    app, srv = _one_slot_app(tmp_path)
    a = app.store.task_create("hdfc statement", "log into my hdfc bank account")
    b = app.store.task_create("count downloads", "count the files in my downloads")
    run(asyncio.wait_for(_run_both(app, a, b), timeout=60))
    srv.stop()
    assert _status(app, a) == "blocked", _status(app, a)
    assert _status(app, b) == "done", (_status(app, b), _texts(app))
    assert any("saved files" in t for t in _texts(app)), _texts(app)


def test_the_report_names_the_blocked_job_and_why(tmp_path):
    app, srv = _one_slot_app(tmp_path)
    a = app.store.task_create("hdfc statement", "log into my hdfc bank account")
    b = app.store.task_create("count downloads", "count the files in my downloads")
    run(asyncio.wait_for(_run_both(app, a, b), timeout=60))
    srv.stop()
    blocked = [t for t in _texts(app) if "Blocked" in t]
    assert blocked, _texts(app)
    assert "hdfc" in blocked[0].lower(), blocked[0]
    assert "login" in blocked[0].lower(), blocked[0]
    assert not any("saved files" in t for t in blocked), blocked
