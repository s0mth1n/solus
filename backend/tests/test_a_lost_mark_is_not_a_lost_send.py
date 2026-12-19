"""A send whose outcome was never recorded is not a send to retry.

Live 12-19: one install check reached his thread as "Install check 5a2e5c
verified successfully." four times inside two minutes, the outbox showed six
copies per check id, and the row was then dead-lettered as "the send did not
reach him". The record could not tell two different failures apart: a send
that went with a delivered mark that failed to write looked exactly like a
send that never went, so the sweep retried a delivery that had already landed
- and then declared it undelivered.

Now a durable marker is written before the send and cleared with the delivered
mark. A marker still there on the next pass means "a send began and its outcome
was never recorded": not a retry, and the verdict says the record cannot tell.
"""
import json
import os
import time

import pytest

from solus.store import StoreOrphaned
from test_core import make_app, run

REPORT = "Install check 5a2e5c verified successfully."


def _task(app):
    # no quiet hours: a held line is not a sent one, and this is about the
    # send's outcome rather than the clock
    app.cfg.quiet_start, app.cfg.quiet_end = 0, 0
    # an origin, so the verdict is owed to him and its wording is what
    # this test reads
    tid = app.store.task_create("Install check", "check the install",
                                origin_msg=1)
    app.store.task_finish(tid, "done", REPORT, [])
    app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                         (time.time() - 120, tid))
    app.store.db.commit()
    return tid


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _dead_letters(app):
    path = os.path.join(str(app.cfg.data_dir), "dead-letter.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def test_a_send_that_began_without_a_recorded_outcome_is_not_resent(tmp_path):
    app, srv = make_app(tmp_path, {})
    try:
        tid = _task(app)
        # the state a lost delivered-mark leaves: the send began, nothing
        # recorded how it ended
        app.store.kv_set(f"deliver_started:{tid}", str(time.time()))
        before = len(_texts(app))
        run(app._delivery_sweep())
        # it did not send the report again
        assert not any(REPORT in t for t in _texts(app)[before:]), _texts(app)
        # and the verdict recorded is the one the record supports
        rec = _dead_letters(app)
        assert rec, "nothing was set aside"
        assert "never recorded" in str(rec[-1].get("reason") or ""), rec[-1]
    finally:
        srv.stop()


def test_a_send_whose_claim_was_lost_is_not_sent_again(tmp_path):
    """The one state the marker is still read for, built the way it happens.

    The sweep reads the claim before this marker now, so a pass that dies
    inside the send is closed by its claim and never reaches here. What does
    reach here is the pass whose CLAIM could not be written: _deliver takes
    that claim with a bare store write and swallows the refusal, so a store
    that refuses that one write and takes the marker's leaves a send that
    began with no claim to show for it. If this branch were deleted, that
    state would be swept as an untouched row and the report said again.
    """
    app, srv = make_app(tmp_path, {})
    try:
        tid = _task(app)
        traced = []
        real_trace = app.trace
        app.trace = lambda ev, **kw: (traced.append((ev, kw)),
                                      real_trace(ev, **kw))
        real_set = app.store.kv_set

        def refuse(key, value):
            if key.startswith("delivery_sending:"):
                raise StoreOrphaned("the write did not land")
            return real_set(key, value)

        async def die(text, **kw):
            raise RuntimeError("the process died in the send")

        app.store.kv_set = refuse
        app.tg.send = die
        try:
            with pytest.raises(RuntimeError):
                run(app._deliver({"task_id": tid, "ok": True,
                                  "text": REPORT, "files": []}))
        finally:
            app.store.kv_set = real_set
        assert not app.store.kv_get(f"delivery_sending:{tid}", ""), \
            "the claim landed, so this is not the state the test names"
        assert app.store.kv_get(f"deliver_started:{tid}", ""), \
            "the marker did not land, so nothing would stop the duplicate"
        del app.tg.send
        run(app._delivery_sweep())
        run(app._delivery_sweep())
        assert not any(REPORT in t for t in _texts(app)), _texts(app)
        verdicts = [kw for ev, kw in traced if ev == "delivery_dead_lettered"]
        assert verdicts, [ev for ev, _ in traced]
        assert "never recorded" in str(verdicts[-1].get("reason") or ""), \
            verdicts[-1]
    finally:
        srv.stop()


def test_a_delivery_with_no_marker_is_still_retried(tmp_path):
    app, srv = make_app(tmp_path, {})
    try:
        tid = _task(app)
        before = len(_texts(app))
        run(app._delivery_sweep())
        assert any(REPORT in t for t in _texts(app)[before:]), _texts(app)
        assert not app.store.kv_get(f"deliver_started:{tid}"), \
            "the marker outlived a delivery that was marked"
    finally:
        srv.stop()


def test_the_uncertain_verdict_says_it_cannot_tell(tmp_path):
    """The sentence itself: when a send began and nothing recorded how it
    ended, "I could not deliver" would be a claim the record does not support.
    The wording is driven here directly, with the owed check stubbed, so the
    sentence is what is under test rather than the path that reaches it."""
    app, srv = make_app(tmp_path, {})
    try:
        tid = _task(app)
        row = app.store.task_get(tid)
        said = []

        async def say(text, *a, **k):
            said.append(str(text))
            return 1
        app._say = say
        app._delivery_owed_to_him = lambda r: True
        run(app._dead_letter(row, 2,
                             "a send began and its outcome was never recorded",
                             uncertain=True))
        assert said, "the verdict was not said at all"
        line = said[0]
        assert "cannot tell whether one result reached you" in line, line
        assert "could not deliver" not in line, line
        assert "did not reach him" not in line, line
    finally:
        srv.stop()
