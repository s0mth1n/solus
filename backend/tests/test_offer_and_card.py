"""A bare yes goes to what is actually waiting.

Three cases, and the third is the one that would silently eat an offer:
- only an offer is pending: the yes answers the offer, not a card sentence;
- only a card is open: the yes answers the card;
- both: the card wins, and the offer survives the answer (main 12-16).
"""

import asyncio
import json
import time

from solus.agent import _CARD_YES
from test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    return app, srv


def _card(app, tid=7):
    ev = asyncio.Event()
    app.pending_approvals[tid] = {
        "event": ev, "granted": False, "action_key": "k",
        "expires": time.time() + 600, "summary": "send the email",
        "label": "send", "gate": "g", "task": 1, "mid": 900,
        "card": {"id": "card-1", "text": "send the email?"}}
    return ev


def _offer(app, tids=(3,)):
    app.store.kv_set("rerun_offer", json.dumps(list(tids)))
    app.store.kv_set("rerun_offer_ts", str(time.time()))


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_with_only_an_offer_pending_a_yes_goes_to_the_offer(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _offer(app)
        took = run(app._typed_approval("yes", {"message_id": 1}))
        assert took is False, "the card path swallowed a yes with an offer open"
        assert not any("no card waiting" in t for t in _said(app)), _said(app)
    finally:
        srv.stop()


def test_with_only_a_card_open_a_yes_answers_the_card(tmp_path):
    app, srv = _app(tmp_path)
    try:
        ev = _card(app)
        took = run(app._typed_approval("yes", {"message_id": 1}))
        assert took is True
        assert ev.is_set()
        assert app.pending_approvals[7]["granted"] is True
    finally:
        srv.stop()


def test_with_both_open_the_card_wins_and_the_offer_survives(tmp_path):
    app, srv = _app(tmp_path)
    try:
        ev = _card(app)
        _offer(app, tids=(3, 4))
        took = run(app._typed_approval("yes", {"message_id": 1}))
        # the card answered, and the offer is still there to be answered
        assert took is True
        assert ev.is_set()
        assert json.loads(app.store.kv_get("rerun_offer", "[]")) == [3, 4]
        # and the next bare yes is for the offer, not for a card that is done
        took2 = run(app._typed_approval("yes", {"message_id": 2}))
        assert took2 is False
    finally:
        srv.stop()


def test_with_nothing_open_the_card_path_claims_nothing(tmp_path):
    # THE RULE CHANGED ON e05a3cdc, DELIBERATELY. This pin used to assert the
    # old behaviour: a bare yes with nothing open got "There is no card
    # waiting on an answer right now" and the turn ended there. Main narrowed
    # the typed-approval path so it claims nothing when no card is live -
    # main already answers a bare yes with "yes to what?", reacts to a bare
    # ok, and sends "do it" to the model as the instruction it is - so the
    # pin now holds the new rule: no card, no claim, no sentence from here.
    app, srv = _app(tmp_path)
    try:
        took = run(app._typed_approval("yes", {"message_id": 1}))
        assert took is False
        assert not any("no card waiting" in t for t in _said(app)), _said(app)
    finally:
        srv.stop()


def test_an_imperative_with_nothing_open_is_not_an_answer(tmp_path):
    app, srv = _app(tmp_path)
    try:
        assert "do it" in _CARD_YES
        took = run(app._typed_approval("do it", {"message_id": 1}))
        assert took is False        # it is an instruction: the turn goes on
    finally:
        srv.stop()
