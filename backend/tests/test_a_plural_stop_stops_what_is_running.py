"""#190: "stop both of those" answered "Nothing running for that." while a row
said running, and the task was not stopped.

The refusal is the bug and the sentence is the symptom: the app held a task
row reading running and denied that anything was running, so he was told to
stop trying while the work carried on. These pin the three outcomes the issue
asks for:

- a plural that names what is live stops all of it (the plural path),
- a plural whose count is not the count that is live names what is running
  and asks, rather than picking one for him,
- a stop naming a subject that is not running says what is running.

Each of them was "Nothing running for that." with the work still going.
"""
import asyncio

from test_core import make_app, run

DESKS = "Best standing desks under 300 dollar"
COFFEE = "Coffee grinders under 100 dollars vs"


def _slow_worker(app, secs=30):
    """A worker that stays running, so the stop has something to stop."""
    async def slow(tid, title, brief, _retry=False):
        app._worker_started.add(tid)
        await asyncio.sleep(secs)
    app._worker_run = slow


def _capture(app):
    sent = []

    async def send(t, reply_to=None, buttons=None):
        sent.append(t)
        return 1
    app.tg.send = send
    return sent


def _statuses(app):
    return {r["title"]: r["status"] for r in app.store.tasks()}


def test_stop_both_of_those_stops_both_running_tasks(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _slow_worker(app)
    sent = _capture(app)

    async def go():
        await app.delegate(DESKS, "b", origin=1)
        await app.delegate(COFFEE, "b", origin=2)
        await asyncio.sleep(0.2)
        assert sorted(_statuses(app).values()) == ["running", "running"]
        await app.handle({"text": "stop both of those", "message_id": 3})
        await asyncio.sleep(0.2)

    run(go())
    st = _statuses(app)
    assert st[DESKS] == "cancelled", st
    assert st[COFFEE] == "cancelled", st
    assert "Nothing running for that." not in sent, sent
    stopped = [t for t in sent if t.startswith("Stopped")]
    assert stopped, sent
    assert "desks" in stopped[-1] and "Coffee" in stopped[-1], stopped
    srv.stop()


def test_stop_both_of_those_with_one_running_names_it_and_asks(tmp_path):
    """"both" with one thing live is a count that does not match: say what is
    running and let him pick. Never a denial, and never a guess at which one
    he means."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _slow_worker(app)
    sent = _capture(app)

    async def go():
        await app.delegate(DESKS, "b", origin=1)
        await asyncio.sleep(0.2)
        await app.handle({"text": "stop both of those", "message_id": 2})
        await asyncio.sleep(0.1)

    run(go())
    assert _statuses(app)[DESKS] == "running", _statuses(app)
    assert "Nothing running for that." not in sent, sent
    line = sent[-1]
    assert "desks" in line and line.endswith("Stop that?"), sent
    srv.stop()


def test_a_stop_naming_nothing_running_says_what_is_running(tmp_path):
    """"stop the Mumbai task" with the desks task running: the subject is not
    running, so the sentence names what is."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _slow_worker(app)
    sent = _capture(app)

    async def go():
        await app.delegate(DESKS, "b", origin=1)
        await asyncio.sleep(0.2)
        await app.handle({"text": "stop the Mumbai task", "message_id": 2})
        await asyncio.sleep(0.1)

    run(go())
    assert _statuses(app)[DESKS] == "running", _statuses(app)
    assert "Nothing running for that." not in sent, sent
    assert "desks" in sent[-1], sent
    srv.stop()


def test_a_plural_stop_with_nothing_live_says_nothing_is_running(tmp_path):
    """With nothing live the denial is true, and it still is not the old
    sentence: "for that" blamed his words for a state that was the app's."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    sent = _capture(app)

    async def go():
        await app.handle({"text": "stop both of those", "message_id": 1})
        await asyncio.sleep(0.1)

    run(go())
    assert sent and sent[-1] == "Nothing is running.", sent
    srv.stop()
