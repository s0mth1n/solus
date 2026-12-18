"""A delivery that cannot be said is retried, bounded, and then set aside.

Live 12-18: task 23's blocked report was swept every ~20 seconds from 01:36,
45 passes in 15 minutes and still going, a log line each time - and the reason
was not transient at all. Its origin_msg was -1797557759928, the app's own
counter for a message posted through /v1/message, so the reply it kept trying
could never be delivered. Two things follow, and both are tested here: an id
that cannot be replied to is routed to a route that can reach him instead of
being retried, and a delivery that keeps failing is bounded, recorded once,
and never swept again.
"""
import asyncio
import json
import os
import time

from test_core import make_app, run

REPORT = "The archive is offline.\nneed_access: the archive login\nSTATUS: BLOCKED"


def _blocked(app, origin_msg=None):
    tid = app.store.task_create("Archive outline", "Outline it",
                                origin_msg=origin_msg)
    app.store.task_finish(tid, "blocked", REPORT, [])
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


def _refuse_everything(app):
    async def refuse(*a, **k):
        return 0
    app.tg.send = refuse
    app.tg.send_proactive = refuse


def test_a_report_whose_origin_cannot_be_replied_to_still_reaches_him(
        tmp_path):
    """A synthetic negative id has no chat message behind it. The reply route
    is not attempted; the proactive fan-out carries the report."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        real = app.tg.send
        replies = []

        async def tg_like(text, reply_to=None, buttons=None, chat_id=None):
            if reply_to is not None:
                replies.append(reply_to)
                if int(reply_to) < 0:
                    return 0        # no such message: the transport refuses
            return await real(text, reply_to=reply_to, buttons=buttons,
                              chat_id=chat_id)

        app.tg.send = tg_like
        tid = _blocked(app, origin_msg=-1797557759928)
        run(app._deliver({"task_id": tid, "ok": False, "text": REPORT,
                          "files": []}))
        assert replies == [], ("a reply was attempted to an id that cannot "
                               f"be replied to: {replies}")
        assert "archive is offline" in " ".join(_texts(app)).lower(), app.tg.sent
        assert app.store.task_get(tid)["delivered"], "the report was not marked"
        assert not _dead_letters(app), "a deliverable report was set aside"
    finally:
        srv.stop()


def test_a_delivery_that_cannot_be_said_is_set_aside_and_not_swept_again(
        tmp_path):
    """N passes, then one record, one trace, and no more attempts."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = _blocked(app, origin_msg=None)     # nothing to reply to either
        _refuse_everything(app)
        tries = []
        for _ in range(app.DELIVERY_MAX_ATTEMPTS + 4):
            run(app._delivery_sweep())
            tries.append(len(_texts(app)))
        letters = _dead_letters(app)
        assert len(letters) == 1, letters
        assert letters[0]["task_id"] == tid
        assert letters[0]["attempts"] >= app.DELIVERY_MAX_ATTEMPTS
        assert letters[0]["reason"], "the record does not say why"
        assert letters[0]["text"].startswith("The archive is offline")
        # bounded: no attempt was made after it was set aside
        assert len(set(tries)) == 1, tries
    finally:
        srv.stop()


def test_the_count_survives_a_restart(tmp_path):
    """The bound is in the store, so a boot does not reset it: a restart is
    not a fresh start for a delivery that has already used its passes.

    THE SECOND APP IS THE POINT. Counting passes on one app object proves
    nothing about a restart - the in-memory counter alone satisfies it - so
    this test stops the first app and builds a second on the same files, with
    no memory carried over, and the bound has to hold from the store alone."""
    first, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = _blocked(first, origin_msg=None)
        _refuse_everything(first)
        for _ in range(first.DELIVERY_MAX_ATTEMPTS - 1):
            run(first._delivery_sweep())
        assert int(first.store.kv_get(f"deliver_tries:{tid}")) == \
            first.DELIVERY_MAX_ATTEMPTS - 1
        assert not _dead_letters(first)
    finally:
        srv.stop()
    # a fresh process: same data folder, nothing in memory
    second, srv2 = make_app(tmp_path, {"front": [], "worker": []})
    try:
        assert not getattr(second, "_deliver_tries", None), \
            "the second app shares memory with the first"
        _refuse_everything(second)
        run(second._delivery_sweep())      # one more pass reaches the bound
        letters = _dead_letters(second)
        assert len(letters) == 1, letters
        assert letters[0]["task_id"] == tid
        assert letters[0]["attempts"] >= second.DELIVERY_MAX_ATTEMPTS
    finally:
        srv2.stop()


def test_a_healthy_delivery_is_untouched_by_the_new_path(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = _blocked(app, origin_msg=None)
        run(app._delivery_sweep())
        said = [t for t in _texts(app) if "archive is offline" in t.lower()]
        assert len(said) == 1, said
        assert app.store.task_get(tid)["delivered"]
        assert not _dead_letters(app)
        # A PASS THAT WORKED USES UP NOTHING. The count is taken after the
        # pass, from the row's own delivered flag; counting every pass would
        # set a healthy delivery aside on its fifth sweep of nothing.
        assert app.store.kv_get(f"deliver_tries:{tid}") is None, \
            "a delivery that worked was counted as a failed attempt"
        run(app._delivery_sweep())               # a second pass says nothing
        said = [t for t in _texts(app) if "archive is offline" in t.lower()]
        assert len(said) == 1, said
    finally:
        srv.stop()


def test_he_is_told_once_and_only_for_a_message_he_sent(tmp_path):
    """A report owed to him gets one line when it is set aside. A row from
    another install - no ask in this store - gets none."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        cur = app.store.db.execute(
            "INSERT INTO messages(session, role, content, ts) VALUES (?,?,?,?)",
            ("chat", "user", "outline the archive", time.time()))
        app.store.db.commit()
        owed = _blocked(app, origin_msg=int(cur.lastrowid))
        stale = _blocked(app, origin_msg=None)
        # the row cannot be said, but the channel works: this is the case
        # where telling him it gave up is possible at all
        real = app._deliver

        async def flaky(res):
            # returns without saying: the live shape (blocked_report_not_said)
            if res.get("task_id") in (owed, stale):
                return None
            return await real(res)
        app._deliver = flaky
        async def go():
            for _ in range(app.DELIVERY_MAX_ATTEMPTS + 2):
                await app._delivery_sweep()
            await asyncio.sleep(0.05)   # the telling is spawned, not awaited
        run(go())
        told = [t for t in _texts(app) if "could not deliver one result" in t]
        assert len(told) == 1, told
        assert len(_dead_letters(app)) == 2, "both rows should be recorded"
        assert {d["task_id"] for d in _dead_letters(app)} == {owed, stale}
    finally:
        srv.stop()
