"""One row for every send, one notice for every failure.

Live 12-19, task 55: he asked for something trivial, the answer was the word
"hi", and the bookkeeping lost the record of the send. The trace has the send
at 04:35:21 (`deliver_step id 55 step "send" len 2 head "Hi"`, then `step
"sent"`), and the delivery ledger has no row for it at all: 95 at 04:06, then
96 at 04:36:23. The two send paths are not the same path - the result left on
the task-delivery path, which on an app-origin turn is `MirrorTG.send`'s app
leg and never reaches the transport that writes the obligation row - so a send
that happened was invisible to the ledger that answers "was he told?".

Downstream, the sweep found the "a send began" marker with no outcome, set the
delivery aside, and said so. The notice went out on the proactive path, which
does write a row and settles it as sent; the task row stayed undelivered, so
the next pass took the same branch again. Eleven copies of one sentence
promising it had stopped rather than send twice, seven dead-letter entries,
and every one of the seven notices recorded as a successful delivery.

So this file holds the three things the record must get right:

- a send that reaches him leaves a row, whichever leg carried it;
- a notice about a failed delivery is never counted as the delivery, and a
  result is either delivered or explicitly set aside;
- a failure produces one notice and one entry, and a repeat is silent.
"""
import asyncio
import json
import os
import time

from solus import mirror
from test_core import make_app, run

APOLOGY = "cannot tell whether one result reached you"
GAVE_UP = "could not deliver one result"


class _Api:
    """The app stream: the leg an app-origin turn actually reaches him on."""

    def __init__(self, works=True):
        self.works = works
        self.events = []

    def emit(self, type_, **kw):
        if not self.works:
            raise RuntimeError("the app is not there")
        self.events.append((type_, kw.get("text")))
        return 1


class _Real:
    """His real channel: reports ids, takes every send. Its own obligation
    rows are not what these tests are about - the app leg is."""

    has_message_ids = True

    def __init__(self, store, inner=None):
        self._store = store
        self._inner = inner
        self.sent = []

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def send(self, text, reply_to=None, buttons=None):
        self.sent.append(text)
        return 4242 + len(self.sent)

    async def send_proactive(self, text, skip_chat=None, trace=None, **kw):
        self.sent.append(text)
        return 1

    async def react(self, message_id, emoji=""):
        return None


def _app_origin_task(app, text="hi", ago=400.0):
    """The live shape: he wrote in the app, so the origin is negative, and the
    answer is one word - which is also what made the silence sweep describe it
    as "finished without an answer"."""
    app.cfg.quiet_start, app.cfg.quiet_end = 0, 0
    app.store.db.execute(
        "INSERT INTO messages(id, session, role, content, ts)"
        " VALUES (?,?,?,?,?)", (-5, "chat", "user", "say hi", time.time()))
    app.store.db.commit()
    tid = app.store.task_create("say hi", "say hi", origin_msg=-5)
    app.store.task_finish(tid, "done", text, [])
    app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                         (time.time() - ago, tid))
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


def test_a_send_the_app_took_leaves_a_delivery_row(tmp_path):
    """THE ROOT. A send on the app leg is a send: it has to leave a row, or
    nothing downstream can tell it happened."""
    app, srv = make_app(tmp_path, {})
    try:
        tg = mirror.MirrorTG(_Real(app.store), _Api())
        mid = run(tg.send("hi", reply_to=-5))
        assert not mid, mid          # the app has no transport id to give
        rows = app.store.delivery_rows()
        assert rows, "the send reached him and left no row in the ledger"
        assert rows[0]["state"] == "sent", rows[0]
        assert rows[0]["summary"].lower().startswith("hi"), rows[0]
    finally:
        srv.stop()


def test_an_app_send_the_app_refused_is_recorded_as_failed(tmp_path):
    """A row that says sent for a line the app never took is the same defect
    wearing the other coat."""
    app, srv = make_app(tmp_path, {})
    try:
        tg = mirror.MirrorTG(_Real(app.store), _Api(works=False))
        run(tg.send("hi", reply_to=-5))
        rows = app.store.delivery_rows()
        assert rows, "a refused app send left no row either"
        assert rows[0]["state"] != "sent", rows[0]
    finally:
        srv.stop()


def test_a_result_the_app_took_is_delivered_not_retried(tmp_path):
    """THE LIVE PATH. The answer reaches him in the app, the row is marked,
    the marker is cleared, and no sweep says anything afterwards."""
    app, srv = make_app(tmp_path, {})
    try:
        app.tg = mirror.MirrorTG(_Real(app.store), _Api())
        tid = _app_origin_task(app, ago=120.0)
        run(app._deliver({"task_id": tid, "ok": True, "text": "hi",
                          "files": []}))
        row = app.store.task_get(tid)
        assert row["delivered"], ("the app took the line and the row still "
                                  "reads undelivered")
        assert not app.store.kv_get(f"deliver_started:{tid}"), \
            "the send marker outlived a send whose outcome is recorded"
        before = len(app.tg.sent)
        for _ in range(3):
            run(app._delivery_sweep())
        assert len(app.tg.sent) == before, app.tg.sent[before:]
        assert not _dead_letters(app), _dead_letters(app)
    finally:
        srv.stop()


def test_one_lost_outcome_is_one_notice_and_one_entry(tmp_path):
    """THE LOOP. Seven passes over a send whose outcome was lost produced
    seven notices and seven entries. It is one failure, so it gets one of
    each, and the passes after it are silent."""
    app, srv = make_app(tmp_path, {})
    try:
        tid = _app_origin_task(app)
        app.store.kv_set(f"deliver_started:{tid}", str(time.time()))
        for _ in range(7):
            run(app._delivery_sweep())
        said = [t for t in _texts(app) if APOLOGY in t]
        assert len(said) == 1, said
        assert len(_dead_letters(app)) == 1, _dead_letters(app)
        assert _dead_letters(app)[0]["task_id"] == tid
    finally:
        srv.stop()


def test_a_notice_is_never_counted_as_the_delivery(tmp_path):
    """A result is either delivered or explicitly set aside. The notice is a
    line about the failure; it cannot be the answer to "did the result
    arrive?", and the row may not be closed as if it had."""
    app, srv = make_app(tmp_path, {})
    try:
        tid = _app_origin_task(app)
        app.store.kv_set(f"deliver_started:{tid}", str(time.time()))
        for _ in range(7):
            run(app._delivery_sweep())
        assert not app.store.task_get(tid)["delivered"], \
            "a notice about a failed delivery closed the result as delivered"
        assert len(_dead_letters(app)) == 1, "the result was neither delivered nor set aside"
    finally:
        srv.stop()


def test_the_silence_sweep_leaves_a_set_aside_row_alone(tmp_path):
    """The live loop ended with `silence_done_no_answer` on a task whose answer
    was one word long: a row already set aside was then described as "finished
    without an answer" and closed. Set aside is a state the other sweep reads,
    not a row it speaks for again."""
    app, srv = make_app(tmp_path, {})
    try:
        tid = _app_origin_task(app)
        app.store.kv_set(f"deliver_started:{tid}", str(time.time()))
        run(app._delivery_sweep())
        before = len(_texts(app))
        run(app._silence_sweep())
        assert len(_texts(app)) == before, _texts(app)[before:]
        assert not app.store.task_get(tid)["delivered"]
    finally:
        srv.stop()


def test_a_refused_send_is_a_retry_not_an_unknowable_one(tmp_path):
    """THE OTHER HALF OF THE RECORD. A send the channel refused has a known
    outcome: it did not go. Leaving the marker standing made every refused
    send "a send began and its outcome was never recorded" - a dead letter and
    a notice on the first transient failure, with the retries the bound exists
    for never happening."""
    app, srv = make_app(tmp_path, {})
    try:
        tid = _app_origin_task(app, text="the archive outline is attached")

        tried = []

        async def refuse(text, *a, **k):
            tried.append(text)      # what he would have read, had it gone
            return 0
        app.tg.send = refuse
        app.tg.send_proactive = refuse
        run(app._deliver({"task_id": tid, "ok": True,
                          "text": "the archive outline is attached",
                          "files": []}))
        assert not app.store.task_get(tid)["delivered"]
        assert not app.store.kv_get(f"deliver_started:{tid}"), \
            "a refused send left a marker that says its outcome is unknown"
        for _ in range(app.DELIVERY_MAX_ATTEMPTS + 2):
            run(app._delivery_sweep())
        assert not any(APOLOGY in t for t in tried), tried
        assert len([t for t in tried if GAVE_UP in t]) == 1, tried
        assert len(_dead_letters(app)) == 1, _dead_letters(app)
    finally:
        srv.stop()

def test_a_failure_is_set_aside_once_however_often_it_is_asked(tmp_path):
    """THE CAP IS THE RECORD'S, NOT THE CALLER'S MEMORY. A second telling of
    the same failure is a second message to a real person, so the record
    refuses it whoever asks and however often - a counter someone remembers to
    check is not a cap, it is a convention."""
    app, srv = make_app(tmp_path, {})
    try:
        tid = _app_origin_task(app)
        row = app.store.task_get(tid)
        for n in (1, 2, 3):
            run(app._dead_letter(
                row, n, "a send began and its outcome was never recorded",
                uncertain=True))
        run(app._dead_letter(row, 4, "the send did not reach him"))
        said = [t for t in _texts(app) if APOLOGY in t or GAVE_UP in t]
        assert len(said) == 1, said
        assert len(_dead_letters(app)) == 1, _dead_letters(app)
    finally:
        srv.stop()

def test_a_restart_does_not_say_a_set_aside_result_again(tmp_path):
    """THE OTHER RESUME PATH. The boot recovery re-queues finished rows that
    were never delivered, and it did not know about the set-aside record, so a
    restart was a fresh start for a delivery that had already had its one
    notice. The live two bursts were five and a half hours apart."""
    app, srv = make_app(tmp_path, {})
    try:
        tid = _app_origin_task(app)
        app.store.kv_set(f"deliver_started:{tid}", str(time.time()))
        run(app._delivery_sweep())          # set aside, one notice
        said = [t for t in _texts(app) if APOLOGY in t]
        assert len(said) == 1, said
        before = len(_texts(app))
        run(app._boot_recovery())
        assert len(_texts(app)) == before, _texts(app)[before:]
        assert len(_dead_letters(app)) == 1, _dead_letters(app)
    finally:
        srv.stop()
