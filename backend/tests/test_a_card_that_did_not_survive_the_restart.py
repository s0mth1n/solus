"""A card open at a restart is gone, and the chat says so.

Measured on `e34f973f` (issue #278), live on Telegram: a card was open, the
process was killed, and after the restart the chat said only "I restarted
before I started: ... Say the word and I'll start it." Nothing about the
card. He answered "yes 1" - the only card he had ever been shown - and the
interrupted turn was replayed instead, with a fresh card and a fresh consent
link behind it.

The card itself cannot survive: the process that would act on a tap is gone,
so the record is closed as interrupted at boot. What must survive is the
truth in the chat - the card he is looking at is not open any more - and the
rule that a number is only ever an answer to a card, never the word that
re-runs a turn.

These go through a real restart: two apps, one data dir, nothing carried in
memory from the first.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app, run


def _texts(app):
    return " ".join(t for k, t in app.tg.sent if k == "text")


def test_a_card_open_at_the_restart_says_it_is_gone(tmp_path):
    from solus import appapi
    words = "message Priya to say I'll be 10 minutes late"
    app1, srv1 = make_app(tmp_path, [])
    appapi.register(app1).emit(
        "approval", approval={"id": "ap-1000000011", "summary": words})
    srv1.stop()
    # the process dies here. Everything the second app knows comes from the
    # data dir, which is the whole point of the defect.
    app2, srv2 = make_app(tmp_path, [])
    try:
        run(app2._boot_recovery())
        said = _texts(app2)
        assert "not open any more" in said, said
        assert "message Priya" in said, said
        assert "Nothing was sent" in said, said
    finally:
        srv2.stop()


def test_a_number_is_not_the_word_that_reruns_the_turn(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        # the restart offered to re-run something, and no card is open
        app.store.kv_set("rerun_offer", json.dumps([4242]))
        app.store.kv_set("rerun_offer_ts", str(time.time()))
        run(app.handle({"text": "yes 1", "message_id": 5}))
        said = _texts(app)
        assert "nothing numbered to answer" in said, said
        assert "not re-run anything" in said, said
        # the offer is still on record: nothing was spent on it
        assert json.loads(app.store.kv_get("rerun_offer", "[]")) == [4242]
    finally:
        srv.stop()


def test_a_numbered_question_does_not_survive_the_restart(tmp_path):
    """The numbering was handed out over the cards that are now closed, so
    the restart clears it: a number that arrives after the restart has
    nothing to answer, and must not be spent as the word that re-runs."""
    from solus import appapi
    app1, srv1 = make_app(tmp_path, [])
    appapi.register(app1).emit(
        "approval", approval={"id": "ap-1000000012",
                              "summary": "send the invoice"})
    app1.store.kv_set("waiting_ask", json.dumps(
        {"kind": "card_offer", "n": 2, "cards": 1, "ts": time.time()}))
    app1.store.kv_set("rerun_offer", json.dumps([4242]))
    app1.store.kv_set("rerun_offer_ts", str(time.time()))
    srv1.stop()
    app2, srv2 = make_app(tmp_path, [])
    try:
        run(app2._boot_recovery())
        assert app2.store.kv_get("waiting_ask", "null") == "null"
        run(app2.handle({"text": "yes 1", "message_id": 7}))
        said = _texts(app2)
        assert "nothing numbered to answer" in said, said
        assert json.loads(app2.store.kv_get("rerun_offer", "[]")) == [4242]
    finally:
        srv2.stop()


def test_a_number_that_names_a_card_that_is_gone_is_not_an_answer(tmp_path):
    """An offer live and a numbered question still on record whose numbers
    name two cards that no longer exist: the number names nothing, so it is
    not the word that re-runs the turn.

    Measured at 57e6d5f9 - the guard then was _live_ask(), which means "a
    question was asked in the last ten minutes", not "something numbered is
    still standing" - and "yes 2" re-ran the interrupted turn. Reachable
    without anyone typing a stale number: a card answered by a tap never
    clears the numbering, and a card's expiry is shorter than the ask's
    ten minutes."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app.store.kv_set("rerun_offer", json.dumps([4242]))
        app.store.kv_set("rerun_offer_ts", str(time.time()))
        app.store.kv_set("waiting_ask", json.dumps({
            "kind": "card_offer", "n": 3, "cards": 2, "ts": time.time(),
            "ids": ["ap-1000000021", "ap-1000000022"]}))
        run(app.handle({"text": "yes 2", "message_id": 8}))
        said = _texts(app)
        assert "Card 2 is not waiting any more" in said, said
        assert "3) rerunning" in said, said
        assert json.loads(app.store.kv_get("rerun_offer", "[]")) == [4242]
    finally:
        srv.stop()


def test_the_refusal_names_a_number_that_works(tmp_path):
    """Following the refusal's own advice has to work.

    The question said 1) card 2) card 3) the job. One card is still waiting,
    so the number it was given is gone: the refusal must name the numbers
    that are waiting, and saying the one it offers for the job must run the
    job. Numbering from what is live instead of from the question put the
    job at 2 in the sentence and at 3 in the guard, and "yes 2" was refused
    with the same sentence - a loop."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app.store.kv_set("rerun_offer", json.dumps([4242]))
        app.store.kv_set("rerun_offer_ts", str(time.time()))
        app.store.kv_set("waiting_ask", json.dumps({
            "kind": "card_offer", "n": 3, "cards": 2, "ts": time.time()}))
        app.pending_approvals["ap-1000000031"] = {"summary": "cmd-0"}
        run(app.handle({"text": "yes 2", "message_id": 11}))
        said = _texts(app)
        assert "Card 2 is not waiting any more" in said, said
        assert "3) rerunning" in said, said
        assert "1) cmd-0" in said, said
        run(app.handle({"text": "yes 3", "message_id": 12}))
        assert json.loads(app.store.kv_get("rerun_offer", "[]")) == [], \
            "the number the refusal offered did not run the job"
    finally:
        srv.stop()


def test_the_number_that_names_the_job_still_runs_it(tmp_path):
    """The other side of the same boundary: the question put the job last,
    the job is still waiting, so its number is the answer it asked for."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app.store.kv_set("rerun_offer", json.dumps([4242]))
        app.store.kv_set("rerun_offer_ts", str(time.time()))
        app.store.kv_set("waiting_ask", json.dumps({
            "kind": "card_offer", "n": 3, "cards": 2, "ts": time.time(),
            "ids": ["ap-1000000021", "ap-1000000022"]}))
        run(app.handle({"text": "yes 3", "message_id": 9}))
        said = _texts(app)
        assert "nothing numbered to answer" not in said, said
        assert json.loads(app.store.kv_get("rerun_offer", "[]")) == []
    finally:
        srv.stop()


def test_a_bare_yes_still_answers_the_offer(tmp_path):
    """The rule must not take the honest yes away: it is the number that is
    not an answer, not the word."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app.store.kv_set("rerun_offer", json.dumps([4242]))
        app.store.kv_set("rerun_offer_ts", str(time.time()))
        run(app.handle({"text": "yes", "message_id": 6}))
        said = _texts(app)
        assert "nothing numbered to answer" not in said, said
        assert json.loads(app.store.kv_get("rerun_offer", "[]")) == []
    finally:
        srv.stop()
