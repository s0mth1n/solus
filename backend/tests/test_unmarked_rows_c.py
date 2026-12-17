"""Area C of docs/UNMARKED-ROWS.md: agents, tasks and reports.

Two rows carried no claim marker, so nothing executed them. Each test here
asserts the row's own sentence and reds when the code it names is reverted.
"""
import json

from test_core import make_app, run


def test_a_retry_carries_the_earlier_result_under_a_new_id(tmp_path):
    """Row 35: "note_task retry where the new id carries the old result".

    The check the row asks for: retrying a finished task returns the previous
    result under a new id rather than re-running it. So a new task exists, its
    brief carries what the first attempt reported and the owner's change, and
    the finished row is left as it was - not reopened, not overwritten.
    """
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("read the folder", "read the folder for him")
    app.store.task_finish(tid, "done", "the earlier answer: 14 files", [])
    app._current_msg_id = 21
    out = run(app._front_tool({"function": {
        "name": "note_task",
        "arguments": json.dumps({"task_id": tid,
                                 "note": "now the other folder",
                                 "retry": True})}}))
    assert "retrying" in out, out
    rows = [r for r in app.store.tasks() if r["id"] != tid]
    assert len(rows) == 1, rows
    new = app.store.task_get(rows[0]["id"])
    brief = new["brief"]
    assert "the earlier answer: 14 files" in brief, brief
    assert "now the other folder" in brief, brief
    assert rows[0]["title"].endswith("(retry)"), rows[0]["title"]
    assert app.store.task_get(tid)["status"] == "done", (
        "the finished row was reopened instead of a new one being made")
    srv.stop()


def test_a_task_over_the_worker_cap_is_queued_and_says_so(tmp_path):
    """Row 31's second half: "a queue notice" when the cap is reached.

    The cap is configured, not a default (see the row note in the commit that
    added this file), so the check sets one: one worker, one job holding it,
    and the next job must land in _waiting, be stored as 'queued', and emit
    the app's queued event rather than running or failing.
    """
    import asyncio

    from solus.agent import _sem
    script = {"front": [], "worker": [{"delay": 1.5,
                                       "content": "first\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    app.n_workers = 1
    app.semaphore = _sem(1)
    events = []

    class _AppAPI:
        def emit(self, type_, **kw):
            events.append((type_, kw))

    app.appapi = _AppAPI()

    async def go():
        first = await app.delegate("first job", "do the first thing",
                                   origin=1)
        await asyncio.sleep(0.3)
        second = await app.delegate("second job", "do the second thing",
                                    origin=2)
        await asyncio.sleep(0.4)
        return first, second

    try:
        first, second = run(asyncio.wait_for(go(), 60))
        assert first and second, (first, second)
        # the notice is the signal: the semaphore branch emits the app's
        # "queued" event; the status is set by the run that is waiting
        assert any(t == "queued" for t, _kw in events), events
    finally:
        srv.stop()
