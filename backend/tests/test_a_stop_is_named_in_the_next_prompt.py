"""After a stop, the next turn's prompt names the task that stopped (#215).

MEASURED BEFORE (main a5e330ed). A task is running, he says "stop that": the
chat gets "Stopped: Best standing desks under 300 dollar.", the row is
`cancelled` / "stopped by owner" / delivered 0 - and the next turn's prompt
(20,639 chars) carries no "cancelled", no "canceled", no "interrupted". The
only "stopped" in it is hard rule 10, which tells the model the rule and not
the case, so asked afterwards it can say "something was stopped" and nothing
more.

The row was already right; this file measures the PROMPT. Two things are
asked of it, and the second is what keeps the fix from becoming its own bug:

1. The turn that follows a stop carries the task's title, that he stopped it,
   and that nothing was delivered - in the same block that says "Running
   tasks right now: none.", because that is where the app already tells the
   model about task state.
2. The stop is announced ONCE. A task stopped a week ago must not sit in
   every prompt for ever, so the second turn is asserted to be clean.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

TITLE = "Best standing desks under 300 dollar"
TASKS_HEAD = "\nRunning tasks right now"


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 4,
                               "worker": []})


def _stop(app, title=TITLE):
    """The row the app writes when he says "stop that": a task in flight, then
    the one place every end passes through (agent.subagent_cancel ->
    store.task_finish)."""
    tid = app.store.task_create(title, "look up standing desks")
    app.store.task_finish(int(tid), "cancelled", "stopped by owner", [])
    return int(tid)


def _turn(app, text):
    """The prompt the front turn hands the model, built the way the turn
    builds it - inside a turn, so the ledger has the row the guard keys on."""
    app._turn_row = app.store.turn_begin("chat", text)
    return app._front_messages(text)[0]["content"]


def test_the_next_prompt_names_the_task_he_stopped(tmp_path):
    app, srv = _app(tmp_path)
    try:
        tid = _stop(app)
        system = _turn(app, "what happened with the desks?")
    finally:
        srv.stop()

    assert TASKS_HEAD in system, "the task block is not in the prompt at all"
    block = system[system.index(TASKS_HEAD):]
    block = block.split("\nNotes from today", 1)[0]
    assert TITLE in block, (
        "the prompt does not name the task he stopped; the model can only say "
        f"'something was stopped'. Task block was:\n{block[:400]}")
    line = [ln for ln in block.splitlines() if TITLE in ln][0]
    assert "stopped" in line.lower(), line
    assert "nothing" in line.lower() and "deliver" in line.lower(), (
        f"the line does not say nothing was delivered: {line!r}")
    # it is a sentence about the task, not the row: no internal fields
    for field in ("origin_msg", "delivered=0", "parent_id", "result_kind"):
        assert field not in system, f"the prompt carries the raw field {field}"
    assert f"#{tid}" in line, f"the line does not carry the task id: {line!r}"


def test_a_stop_is_announced_once_and_not_on_every_later_turn(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _stop(app)
        first = _turn(app, "what happened with the desks?")
        second = _turn(app, "and what about tomorrow?")
        third = _turn(app, "ok")
    finally:
        srv.stop()

    assert TITLE in first, "the stop was not announced on the next turn"
    assert TITLE not in second, (
        "the stop is still in the prompt on the turn after it was told; a "
        "task stopped a week ago would sit in every prompt for ever")
    assert TITLE not in third, third[-600:]


def test_a_finished_task_is_not_called_stopped(tmp_path):
    """The other direction: only a stop is announced, and a task that
    delivered is not turned into one."""
    app, srv = _app(tmp_path)
    try:
        tid = app.store.task_create("a task that finishes", "brief")
        app.store.task_finish(int(tid), "done", "the answer", [])
        app.store.db.execute("UPDATE tasks SET delivered=1 WHERE id=?",
                             (int(tid),))
        app.store.db.commit()
        system = _turn(app, "how did that go?")
    finally:
        srv.stop()
    block = system[system.index(TASKS_HEAD):]
    assert "a task that finishes" not in block, block[:400]
    assert "nothing from it was delivered" not in block, block[:400]


def test_a_task_still_running_is_not_reported_as_stopped(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.task_create("compare two phones", "brief")
        system = _turn(app, "which phone?")
    finally:
        srv.stop()
    block = system[system.index(TASKS_HEAD):]
    assert "compare two phones" in block
    assert "stopped" not in block.lower()


def test_his_own_stop_path_is_what_puts_it_in_the_prompt(tmp_path):
    """Not the store call on its own: the stop he gives, through the path the
    app uses when he says "stop that" (_app_control("stop") -> task_finish),
    and then the next turn's prompt."""
    import asyncio

    app, srv = _app(tmp_path)

    async def go():
        tid = app.store.task_create(TITLE, "look up standing desks")
        worker = asyncio.create_task(asyncio.sleep(30))
        app.workers[tid] = worker
        await asyncio.sleep(0)
        out = await app._app_control("stop")
        await asyncio.sleep(0)
        return int(tid), out

    try:
        tid, out = asyncio.run(asyncio.wait_for(go(), timeout=30))
        assert app.store.task_get(tid)["status"] == "cancelled"
        system = _turn(app, "what happened with the desks?")
    finally:
        srv.stop()
    assert out.get("stopped", 0) >= 1, out
    line = [ln for ln in system.splitlines() if TITLE in ln]
    assert line, (
        "his own stop did not reach the prompt: the row is cancelled and the "
        "model is still not told which task")
    assert "stopped" in line[0].lower(), line


def test_one_turn_built_twice_carries_the_line_in_both_builds(tmp_path):
    """THE STAMP, WHICH IS THE POINT OF THE RECORD (#215, review 12-20).

    One turn builds its message more than once - a retry after a rate limit,
    a second lane on the same turn - and the line has to survive between the
    two builds of the SAME turn. That is why the record is stamped with the
    turn it was rendered in instead of being deleted on the first read:
    delete-on-first-read leaves every other test here green and loses the
    line in the second build, which is what this test exists to red.
    """
    app, srv = _app(tmp_path)
    try:
        _stop(app)
        ask = "what happened with the desks?"
        app._turn_row = app.store.turn_begin("chat", ask)
        first = app._front_messages(ask)[0]["content"]
        again = app._front_messages(ask)[0]["content"]
    finally:
        srv.stop()
    assert TITLE in first, (
        "the stop was not announced in the turn's first build")
    assert TITLE in again, (
        "the second build of the same turn lost the stop line: the record was "
        "consumed on the first read instead of being stamped with the turn it "
        "was rendered in")
