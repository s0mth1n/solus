"""A turn that starts two jobs says so once, and names both.

BACKLOG block 1, the parallel line: work split in two gets one plain line at
the start ("checking flights and hotels"), naming jobs, never agents, tools or
steps. The group path (delegate_group) has said one line for the whole group
since 12-17 (test_group_ack.py). A turn that starts two separate jobs did not:
each delegate armed its own start line, so a split ask cost two messages, each
naming half of it.

The turn here says nothing of its own, so the start line is the only thing that
can speak, and the jobs are held running so nothing else can.
"""
import asyncio

from test_core import make_app, run

TWO_JOBS = {"tool_calls": [
    ("delegate_task", {"title": "flights to Goa", "brief": "find flights"}),
    ("delegate_task", {"title": "hotels in Goa", "brief": "find hotels"}),
]}

ONE_JOB = {"tool_calls": [
    ("delegate_task", {"title": "deserts table", "brief": "make a table"}),
]}


def _capture(app):
    sent = []

    async def send(t, reply_to=None, buttons=None):
        sent.append(t)
        return len(sent)

    app.tg.send = send
    return sent


def _drive(app, text, message_id, sent, want_tasks):
    """Send the ask, then wait past the turn-end grace so a second line, if one
    were coming, has landed before the count is read."""

    async def go():
        await app.handle({"text": text, "message_id": message_id})
        for _ in range(200):
            if sent:
                break
            await asyncio.sleep(0.05)
        for _ in range(60):
            if len(app.store.tasks()) >= want_tasks:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)

    run(asyncio.wait_for(go(), 60))


def test_a_turn_that_starts_two_jobs_says_it_once_and_names_both(tmp_path):
    app, srv = make_app(tmp_path, {"front": [TWO_JOBS, {"content": ""}],
                                   "worker": []})
    app.cfg.ack_delay_s = 3600.0        # only the turn-end flush can speak
    app._start_worker = lambda *a, **k: None    # both jobs stay running
    sent = _capture(app)
    try:
        _drive(app, "flights and hotels to goa", 7, sent, 2)
        rows = app.store.tasks()
        assert len(rows) == 2, rows
        assert len(sent) == 1, sent
        line = sent[0].lower()
        assert "flights" in line and "hotels" in line, sent
        for word in ("agent", "worker", "tool", "step"):
            assert word not in line, (word, sent)
    finally:
        srv.stop()


def test_one_job_still_gets_its_own_line(tmp_path):
    """The other half: the single-job path is not swallowed by the new one."""
    app, srv = make_app(tmp_path, {"front": [ONE_JOB, {"content": ""}],
                                   "worker": []})
    app.cfg.ack_delay_s = 3600.0
    app._start_worker = lambda *a, **k: None
    sent = _capture(app)
    try:
        _drive(app, "make a deserts table", 8, sent, 1)
        assert len(app.store.tasks()) == 1, app.store.tasks()
        assert len(sent) == 1, sent
        # one line, and not the multi-job line: the single path is unchanged
        assert " and " not in sent[0].lower(), sent
    finally:
        srv.stop()


def test_the_turn_end_flush_says_one_line_for_two_jobs(tmp_path):
    """The other way a turn can end with two jobs and no words of its own: the
    start lines are armed and the turn says nothing, so the turn-end flush is
    what speaks. It used to send one line per job."""
    app, srv = make_app(tmp_path, [])
    app.cfg.ack_delay_s = 3600.0
    app._start_worker = lambda *a, **k: None
    sent = _capture(app)
    one = app.store.task_create("deserts table", "make a deserts table")
    two = app.store.task_create("fruit names", "write five fruit names")
    try:
        async def go():
            app.__dict__["_turn_acks"] = [(one, 9, "make a deserts table"),
                                          (two, 9, "write five fruit names")]
            app._flush_armed_acks()
            for _ in range(100):
                if sent:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)

        run(asyncio.wait_for(go(), 30))
        assert len(sent) == 1, sent
        line = sent[0].lower()
        assert "deserts" in line and "fruit" in line, sent
    finally:
        srv.stop()
