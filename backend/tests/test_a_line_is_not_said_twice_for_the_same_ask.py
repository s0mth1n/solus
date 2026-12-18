"""The funnel does not say the same line twice for the same ask.

Every other guard against a duplicate is a mark written after the line went
out, so the one place a line leaves had none of its own: a sweep that ran
twice, or a retry ladder whose first attempt landed, put the same sentence in
front of him twice.

THE ASK IS PART OF THE KEY. On channel and text alone the backstop goes quiet
on a new question - two different asks that both answer "Done." inside ten
seconds, or the same question asked twice - and handing the caller the first id
makes the retry ladder believe a line went that never did. One line delivered
twice for ONE request is what this is for, so the request is in the key, and
both directions are pinned here.
"""
from solus import agent as A
from test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    seen = []
    app.trace = lambda ev, **kw: seen.append((ev, kw))
    return app, srv, seen


def test_the_same_line_for_the_same_ask_is_dropped_and_recorded(tmp_path):
    app, srv, seen = _app(tmp_path)
    try:
        run(app._say("the same line", reply_to=7))
        run(app._say("the same line", reply_to=7))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 1, app.tg.sent
    dropped = [kw for ev, kw in seen if ev == "duplicate_suppressed"]
    assert len(dropped) == 1, seen
    assert dropped[0]["chars"] == len("the same line"), dropped
    assert dropped[0]["ask"] == "7", dropped


def test_the_same_line_for_two_different_asks_is_delivered_twice(tmp_path):
    """He asks two different things; both answers happen to be "Done.".

    The second is a new answer to a new question and must reach him, however
    close behind the first it is.
    """
    app, srv, seen = _app(tmp_path)
    try:
        run(app._say("Done.", reply_to=7))
        run(app._say("Done.", reply_to=8))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 2, app.tg.sent
    assert not [kw for ev, kw in seen if ev == "duplicate_suppressed"], seen


def test_the_same_sentence_a_minute_later_is_not_a_duplicate(tmp_path):
    """The window is short: two identical sentences later are a person
    talking, and a backstop that never sends twice is not a backstop."""
    app, srv, seen = _app(tmp_path)
    try:
        run(app._say("the same line", reply_to=7))
        # half a minute later: older than the window, and the case a widened
        # window would wrongly swallow
        for key in list(app.__dict__.get("_said_recently", {})):
            ts, mid = app._said_recently[key]
            app._said_recently[key] = (ts - 30, mid)
        run(app._say("the same line", reply_to=7))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 2, app.tg.sent
    assert not [kw for ev, kw in seen if ev == "duplicate_suppressed"]


def test_a_different_line_is_never_dropped(tmp_path):
    app, srv, seen = _app(tmp_path)
    try:
        run(app._say("one line", reply_to=7))
        run(app._say("another line", reply_to=7))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 2, app.tg.sent
    assert not [kw for ev, kw in seen if ev == "duplicate_suppressed"]


def test_the_window_is_the_configured_one(tmp_path, monkeypatch):
    """Pinned to the constant, so the window cannot grow by accident: with it
    set to zero the same line goes twice."""
    app, srv, seen = _app(tmp_path)
    monkeypatch.setattr(A, "DUPLICATE_WINDOW_S", 0.0)
    try:
        run(app._say("the same line", reply_to=7))
        run(app._say("the same line", reply_to=7))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 2, app.tg.sent


<<<<<<< HEAD
def test_a_suppressed_line_returns_nothing_and_leaves_no_row(tmp_path):
    """A SUPPRESSION IS NOT A SEND, AND MUST NOT LOOK LIKE ONE (12-18).

    The guard used to hand the caller the first send's id. _cap_blind_check
    writes "warned" to the kv store before it sends and a message row after,
    so a suppressed warning recorded both while nothing left the box - and
    test_cost17 caught it as a warning that never reached him.

    Two things pinned here: the suppressed call answers 0, the same answer an
    empty or failed send gives, and the messages table gains no row for it.
    """
    app, srv, seen = _app(tmp_path)
    try:
        first = run(app._say("a line he got", reply_to=7))
        rows_before = len(app.store.db.execute(
            "SELECT id FROM messages").fetchall())
        second = run(app._say("a line he got", reply_to=7))
        rows_after = len(app.store.db.execute(
            "SELECT id FROM messages").fetchall())
    finally:
        srv.stop()
    assert first, "the first line did not go out"
    assert not second, (
        f"a suppressed line answered {second!r}, which a caller reads as sent")
    assert len(app.tg.sent) == 1, app.tg.sent
    assert rows_after == rows_before, (
        "a suppressed line wrote a message row: " + str(rows_after))


def test_a_line_whose_first_attempt_was_refused_is_not_suppressed(tmp_path):
    """A REFUSAL IS NOT A DUPLICATE (12-18). The guard's mark is written
    before the send, so the first attempt the transport refused left an entry
    with no id - and then swallowed the retry that would have worked. Only a
    line that landed is worth suppressing."""
    app, srv, seen = _app(tmp_path)
    real = app.tg.send

    async def _refuse(t, reply_to=None, buttons=None, chat_id=None):
        return None

    try:
        app.tg.send = _refuse
        assert not run(app._say("a line that did not go", reply_to=7))
        app.tg.send = real
        assert run(app._say("a line that did not go", reply_to=7)), (
            "the retry was suppressed by the attempt that never landed")
    finally:
        app.tg.send = real
        srv.stop()
    assert len(app.tg.sent) == 1, app.tg.sent


def test_a_suppressed_card_answers_with_the_earlier_id(tmp_path):
    """A CARD IS NOT A LINE (12-18). A suppressed line answers 0 because this
    call sent nothing. A suppressed CARD is different in one way that matters:
    the earlier card did go, it is still live, and its id is the handle he
    needs to answer the approval - so the guard hands that id back instead of
    taking away the only way to answer it."""
    app, srv, seen = _app(tmp_path)
    buttons = [("Yes", "yes"), ("No", "no")]
    try:
        first = run(app._say("run the migration?", buttons=buttons))
        second = run(app._say("run the migration?", buttons=buttons))
    finally:
        srv.stop()
    assert first, "the card did not go out"
    assert second == first, (
        f"a suppressed card answered {second!r}, so its handle is lost and the "
        "approval cannot be answered")
    assert len(app.tg.sent) == 1, app.tg.sent


def test_a_suppressed_plain_line_still_answers_nothing(tmp_path):
    """The other direction, and the one that stops a record lying: the card
    rule is not a licence for a plain line to hand back an id it did not
    send."""
    app, srv, seen = _app(tmp_path)
    try:
        first = run(app._say("plain line", reply_to=7))
        second = run(app._say("plain line", reply_to=7))
    finally:
        srv.stop()
    assert first
    assert second == 0, f"a suppressed plain line answered {second!r}"
=======
def test_a_retry_clears_its_own_ask_and_leaves_the_others_alone(tmp_path):
    """The state change that makes the next line a different act is the retry
    (main 12-18, the third caller to find this). It clears the memory for the
    message it is about to answer again - and only that message: a clear that
    took the whole dict would suppress nothing at all for ten seconds after
    any retry, which is the opposite failure."""
    app, srv, _seen = _app(tmp_path)
    try:
        run(app._say("the same line", reply_to=7))
        run(app._say("another line", reply_to=9))
        tid = app.store.task_create("disk check", "how much disk is free",
                                    origin_msg=7)
        app.store.task_finish(tid, "done", "About 42G of disk is free.", [])
        app.workers.pop(tid, None)
        async def _retry():
            return app.subagent_retry(tid)
        assert run(_retry()).get("ok") is True
        keys = list(app._said_recently)
        # the line the first run delivered is not held any more: the retry may
        # say it again. The retry's own ack is a different line and may stand.
        # Read the origin by the guard's own name for its position rather than
        # by index here: the key's shape is the guard's to change, and a test
        # that pins the tuple length fails the day it grows - which is the
        # failure mode this whole file exists to catch.
        pos = app._DUP_KEY_ORIGIN

        def _has(text, origin):
            return [k for k in keys
                    if k[1] == text and str(k[pos]) == origin]

        assert not _has("the same line", "7"), keys
        assert _has("another line", "9"), keys
    finally:
        srv.stop()
>>>>>>> g2/solus/retry-report
