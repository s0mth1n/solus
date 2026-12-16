"""A yes that arrives too late.

The numbering a question prints means something for ten minutes, and a card
means something until it expires. Measured before this row, with the stored
timestamps aged rather than the clock mocked (so the code reads real time):

- a question answered fifteen minutes later: "1" fell through to the model,
  the question was silently dropped, and neither the card nor the job moved.
- a yes after the card's own expiry: the model answered, and nothing said the
  approval had expired.
- a yes to a rerun offer for a job that had since finished: the job ran a
  SECOND time.

What each does now: the stale question is put again if the things it named
are still waiting (and said to be stale if they are not); an expired approval
says it expired and that nothing ran; a job that already finished is not run
twice, and the offer stays so that saying it again does run it.
"""
import asyncio
import json
import time

from test_core import make_app, run


def _app(tmp_path, front=4):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * front,
                               "worker": [{"content": "done"}] * 4})


def _said(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _offer(app, tid, age=0):
    app.store.kv_set("rerun_offer", json.dumps([tid]))
    app.store.kv_set("rerun_offer_ts", str(time.time() - age))


def _send(app, text, mid):
    run(app.handle({"text": text, "message_id": mid}))
    run(asyncio.sleep(0.4))


def test_a_question_answered_fifteen_minutes_later_is_put_again(tmp_path):
    app, srv = _app(tmp_path)
    tid = app.store.task_create("One-page monsoon history PDF", "brief", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    _offer(app, tid)

    async def go():
        card = asyncio.create_task(app._ask_approval(
            1, "cmd-0", "", label="card-0", kind="command"))
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 970})
        await asyncio.sleep(0.3)
        # the question ages past its window, as it would overnight
        ask = json.loads(app.store.kv_get("waiting_ask", "null"))
        ask["ts"] = time.time() - 15 * 60
        app.store.kv_set("waiting_ask", json.dumps(ask))
        await app.handle({"text": "1", "message_id": 971})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    said = _said(app)
    assert "Say 'yes 2' for the job" in said[-1], said      # asked again
    assert not any("Approved by your reply" in t for t in said), said


def test_a_yes_after_the_card_expired_says_so(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        card = asyncio.create_task(app._ask_approval(
            1, "cmd-0", "", label="card-0", kind="command"))
        await asyncio.sleep(0.2)
        for p in app.pending_approvals.values():
            p["expires"] = time.time() - 60
        await app.handle({"text": "yes", "message_id": 972})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    said = _said(app)
    assert any("approval expired" in t for t in said), said
    assert not any("MODEL ANSWER" in t for t in said), said


def test_a_job_that_already_finished_is_not_run_twice(tmp_path):
    app, srv = _app(tmp_path)
    tid = app.store.task_create("One-page monsoon history PDF", "brief", 1)
    app.store.task_finish(tid, "done", "ok", [])
    _offer(app, tid)
    _send(app, "yes", 973)
    srv.stop()
    assert len(app.store.tasks()) == 1, [t["title"] for t in app.store.tasks()]
    assert any("already finished" in t for t in _said(app)), _said(app)


def test_the_spent_offer_does_not_linger(tmp_path):
    """It is done, so the offer is spent: a second yes does not resurrect it
    and does not run the job. Asking for the work again is an ordinary
    request, which is the sentence he is given."""
    app, srv = _app(tmp_path)
    tid = app.store.task_create("One-page monsoon history PDF", "brief", 1)
    app.store.task_finish(tid, "done", "ok", [])
    _offer(app, tid)
    _send(app, "yes", 974)
    assert app.store.kv_get("rerun_offer", "[]") == "[]"
    _send(app, "yes", 975)
    srv.stop()
    assert len(app.store.tasks()) == 1, [t["title"] for t in app.store.tasks()]


def test_a_cut_off_job_still_reruns(tmp_path):
    """The control: the ordinary case must not be caught by the new guard."""
    app, srv = _app(tmp_path)
    tid = app.store.task_create("One-page monsoon history PDF", "brief", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    _offer(app, tid)
    _send(app, "yes", 976)
    srv.stop()
    assert len(app.store.tasks()) == 2, [t["title"] for t in app.store.tasks()]


def test_a_yes_to_an_expired_offer_says_so_and_puts_it_back(tmp_path):
    """"Yes to what?" put it on him. He answered the question the app asked;
    the app is the one that let it expire, so the app says so - and puts the
    offer back, which is what makes the sentence true. Nothing runs until
    his next word."""
    app, srv = _app(tmp_path)
    tid = app.store.task_create("One-page monsoon history PDF", "brief", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    _offer(app, tid, age=3 * 3600)          # three hours: past the offer TTL
    _send(app, "yes", 977)
    said = _said(app)
    assert any("expired before you got to it" in t for t in said), said
    assert not any("Yes to what" in t for t in said), said
    assert len(app.store.tasks()) == 1, [t["title"] for t in app.store.tasks()]
    assert json.loads(app.store.kv_get("rerun_offer", "[]")) == [tid]
    _send(app, "yes", 978)                  # the next word runs it
    srv.stop()
    assert len(app.store.tasks()) == 2, [t["title"] for t in app.store.tasks()]
