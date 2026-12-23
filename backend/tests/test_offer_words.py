"""The word he would actually use, against the line he was actually shown.

Two live holes of one class (12-16), both found by auditing every early
return on the front path against the question "can an offer be pending
here?":

- "ok" after "say the word and I'll start it" was a thumbs-up and no task:
  the bare-ack guard reacted and returned before the turn.
- with every provider down, a yes to the restart offer was answered "No
  model is reachable right now", when starting the task he had already been
  offered needs no model at all.

Both now ask one predicate - is there an offer, a card, or a last line that
offers something - instead of each guard carrying its own list. The offer is
written to the kv here rather than left to _boot_recovery, because whether
the notice records what it promised is another row's business; this file is
about the word.
"""
import asyncio
import json
import time

from test_core import make_app, run
from stick import offline


def _offer_app(tmp_path, record=True, line=True):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}] * 4})
    tid = app.store.task_create(
        "One-page monsoon history PDF",
        "Write a one-page history of the monsoon in India as a PDF", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    if record:
        app.store.kv_set("rerun_offer", json.dumps([tid]))
        app.store.kv_set("rerun_offer_ts", str(time.time()))
    if line:
        app.store.add_message(
            "main", "assistant",
            'I restarted before I started: "write a one-page history of the '
            'monsoon". Say the word and I\'ll start it.')
    return app, srv, tid


def _send(app, text, mid=900):
    run(app.handle({"text": text, "message_id": mid}))
    run(asyncio.sleep(0.4))


def _monsoon(app):
    return sum("monsoon" in t["title"].lower() for t in app.store.tasks())


def test_ok_after_the_notice_starts_the_rerun(tmp_path):
    for word in ("ok", "okay"):
        app, srv, _ = _offer_app(tmp_path / word)
        _send(app, word)
        srv.stop()
        assert _monsoon(app) == 2, (word, [t["title"]
                                           for t in app.store.tasks()])
        assert app.store.kv_get("rerun_offer", "[]") == "[]", word


def test_an_acknowledgement_is_still_an_acknowledgement(tmp_path):
    """The other side: "k" and "cool" are not yeses, and an offer waiting
    must not turn them into one. Only the words that are a yes answer."""
    for word in ("k", "cool", "got it"):
        app, srv, _ = _offer_app(tmp_path / word.replace(" ", "_"))
        _send(app, word)
        srv.stop()
        assert _monsoon(app) == 1, (word, [t["title"]
                                           for t in app.store.tasks()])
        assert app.store.kv_get("rerun_offer", "[]") != "[]", word


def test_a_yes_is_honoured_with_every_provider_down(tmp_path):
    """The offer path is local: starting the task he was offered needs no
    model, so a yes is honoured even when every provider is down."""
    app, srv, _ = _offer_app(tmp_path)
    said = []
    orig = app.tg.send

    async def cap(*a, **k):
        said.append(a[0] if a else k.get("text"))
        return await orig(*a, **k)

    app.tg.send = cap
    offline.every_provider_down = lambda self: True
    try:
        _send(app, "yes")
    finally:
        offline.every_provider_down = _ORIG_DOWN
    srv.stop()
    assert _monsoon(app) == 2, [t["title"] for t in app.store.tasks()]
    assert not any("No model is reachable" in (t or "") for t in said), said


def test_a_question_still_falls_to_the_offline_line(tmp_path):
    """With providers down and no yes to honour, the offline line is still
    what answers: the branch was narrowed, not removed."""
    app, srv, _ = _offer_app(tmp_path)
    said = []
    orig = app.tg.send

    async def cap(*a, **k):
        said.append(a[0] if a else k.get("text"))
        return await orig(*a, **k)

    app.tg.send = cap
    offline.every_provider_down = lambda self: True
    try:
        _send(app, "what is the weather in pune")
    finally:
        offline.every_provider_down = _ORIG_DOWN
    srv.stop()
    assert any("No model is reachable" in (t or "") for t in said), said
    assert _monsoon(app) == 1, [t["title"] for t in app.store.tasks()]


_ORIG_DOWN = offline.every_provider_down


# ---- the real notice, not a kv the test set itself (main 12-16) ----
#
# Case 16 from the acceptance sweep: the notice said "Say the word and I'll
# rerun it", and "ok" got a thumbs-up and nothing else, because the ids were
# written in the except branch of the downtime block instead of where the
# promise is made. Every test above sets the kv itself, so none of them
# could see it. These two go through _boot_recovery.

def test_the_rerun_offer_is_recorded_where_the_notice_is_made(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}] * 2})
    tid = app.store.task_create(
        "One-page monsoon history PDF",
        "Write a one-page history of the monsoon in India as a PDF", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    said = []
    orig = app.tg.send

    async def cap(*a, **k):
        said.append(a[0] if a else k.get("text"))
        return await orig(*a, **k)

    app.tg.send = cap
    run(app._boot_recovery())
    notice = [t for t in said if t]
    assert any("Say the word and I'll rerun it" in t for t in notice), notice
    # the promise and the record are written by the same code
    assert json.loads(app.store.kv_get("rerun_offer", "[]")) == [tid]
    _send(app, "ok")
    srv.stop()
    assert _monsoon(app) == 2, [t["title"] for t in app.store.tasks()]
