"""#190: "stop both of those" answered "Nothing running for that." while a row
said running, and the task was not stopped.

The refusal is the bug and the sentence is the symptom: the app held a task
row reading running and denied that anything was running, so he was told to
stop trying while the work carried on. These pin the outcomes the issue asks
for:

- a plural that names what is live stops all of it (the plural path),
- a plural whose count is not the count that is live names what is running
  and asks, rather than picking one for him,
- a stop naming a subject that is not running says what is running,
- and a stop never reads as though it covered a row it left waiting.

Each of them was "Nothing running for that." with the work still going.

WAIT ON THE STATE, NOT ON A DURATION (12-20, #201). The first version slept
200ms after two delegates and asserted both rows were running. That is how
long two delegates take on an idle box; on a loaded runner the second had not
started, the assertion failed before the stop was exercised, and the red
named the stop. Every wait here is a bound on how long the state may take,
never a claim about how fast the box is.
"""
import asyncio
import time

from test_core import make_app, run

DESKS = "Best standing desks under 300 dollar"
COFFEE = "Coffee grinders under 100 dollars vs"


async def _until(pred, tries=400, gap=0.02):
    """Wait for the state the test needs, with a bound rather than a sleep."""
    for _ in range(tries):
        if pred():
            return True
        await asyncio.sleep(gap)
    return False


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


def _queue_row(app, title, origin):
    """A task row the scheduler has queued: on his list, not started."""
    tid = app.store.task_create(title, "b", origin_msg=origin)
    app.store.db.execute("UPDATE tasks SET status='queued' WHERE id=?", (tid,))
    app.store.db.commit()
    return tid


def test_stop_both_of_those_stops_both_running_tasks(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _slow_worker(app)
    sent = _capture(app)

    async def go():
        await app.delegate(DESKS, "b", origin=1)
        await app.delegate(COFFEE, "b", origin=2)
        both = await _until(
            lambda: sorted(_statuses(app).values()) == ["running", "running"])
        assert both, _statuses(app)
        await app.handle({"text": "stop both of those", "message_id": 3})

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
        assert await _until(
            lambda: _statuses(app).get(DESKS) == "running"), _statuses(app)
        await app.handle({"text": "stop both of those", "message_id": 2})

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
        assert await _until(
            lambda: _statuses(app).get(DESKS) == "running"), _statuses(app)
        await app.handle({"text": "stop the Mumbai task", "message_id": 2})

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

    run(go())
    assert sent and sent[-1] == "Nothing is running.", sent
    srv.stop()


def test_stop_both_of_those_with_the_second_request_not_yet_a_task(tmp_path):
    """The shape it was reported in: one task running and the second request of
    the same breath still parked, not a task row yet. "both" is two things and
    both stop - the running task and the turn that had not started."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _slow_worker(app)
    sent = _capture(app)

    async def hang(msgs, **kw):
        await asyncio.sleep(30)
    app.llm.chat = hang

    async def go():
        await app.delegate(DESKS, "b", origin=1)
        assert await _until(
            lambda: _statuses(app).get(DESKS) == "running"), _statuses(app)
        async with app._handle_lock:
            parked = asyncio.create_task(app._safe_handle(
                {"text": COFFEE, "message_id": 2}))
            # the second request is live once it is registered, whichever map
            # holds it: waiting for that is the state, not a duration
            registered = await _until(
                lambda: 2 in app._tt()[0]
                or 2 in getattr(app, "_queued_turns", {}))
            assert registered, "the parked request never registered"
            await app.handle({"text": "stop both of those", "message_id": 3})
        return parked

    parked = run(go())
    assert _statuses(app)[DESKS] == "cancelled", _statuses(app)
    assert sent[-1] == "Stopped: " + DESKS + ".", sent
    assert 2 in app._cancelled_msgs, "the parked request was not dropped"
    parked.cancel()
    srv.stop()


def test_stop_both_of_those_stops_two_watches(tmp_path):
    """A watch is on the list he reads - "Watching: ... every 1h" - so a plural
    stop counts it and stops it. Two watches and no task used to answer
    "Nothing is running." while both kept watching."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    sent = _capture(app)
    app.store.watch_add("https://example.com/a", "changed", None,
                        3600, time.time())
    app.store.watch_add("https://example.com/b", "changed", None,
                        3600, time.time())

    async def go():
        await app.handle({"text": "stop both of those", "message_id": 1})

    run(go())
    assert [w for w in app.store.watch_list() if w["active"]] == []
    assert "Nothing is running." not in sent, sent
    assert sent[-1].startswith("Stopped watching "), sent
    assert "example.com/a" in sent[-1] and "example.com/b" in sent[-1], sent
    srv.stop()


def test_a_plural_stop_says_what_it_left_waiting(tmp_path):
    """A queued row is on the list he reads and this stop does not touch it.
    "Stopped: <the running one>." alone would be a stop claiming work it left
    running, which is #190's claim one status over."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _slow_worker(app)
    sent = _capture(app)

    async def go():
        await app.delegate(DESKS, "b", origin=1)
        assert await _until(
            lambda: _statuses(app).get(DESKS) == "running"), _statuses(app)
        _queue_row(app, COFFEE, 2)
        await app.handle({"text": "stop those", "message_id": 3})

    run(go())
    st = _statuses(app)
    assert st[DESKS] == "cancelled", st
    assert st[COFFEE] == "queued", st
    assert sent[-1].startswith("Stopped: " + DESKS), sent
    assert "still waiting to start" in sent[-1], sent
    assert "Coffee" in sent[-1], sent
    srv.stop()


def test_a_plural_stop_with_only_a_queued_row_names_it(tmp_path):
    """"Nothing is running." is true of the running set and false about his
    list if a row is waiting, so the waiting row is named with it."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    sent = _capture(app)
    _queue_row(app, COFFEE, 1)

    async def go():
        await app.handle({"text": "stop both of those", "message_id": 2})

    run(go())
    assert "Nothing is running." in sent[-1], sent
    assert "still waiting to start" in sent[-1], sent
    assert "Coffee" in sent[-1], sent
    assert _statuses(app)[COFFEE] == "queued", _statuses(app)
    srv.stop()
