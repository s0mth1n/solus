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


def test_with_both_open_a_bare_yes_asks_and_acts_on_neither(tmp_path):
    # THE RULE CHANGED ON 12-16, DELIBERATELY (main). This pin used to hold
    # "the card wins and the offer survives": a bare yes approved the card
    # whichever of the two was newer, and never mentioned the job still
    # waiting - the one mistake he cannot see, because he was promised a
    # rerun and a command he had half-forgotten ran instead. A card and an
    # offer now ask, naming both, and act on neither until he picks.
    app, srv = _app(tmp_path)
    try:
        ev = _card(app)
        _offer(app, tids=(3, 4))
        took = run(app._typed_approval("yes", {"message_id": 1}))
        assert took is True
        assert not ev.is_set()          # the card was not approved
        assert json.loads(app.store.kv_get("rerun_offer", "[]")) == [3, 4]
        line = _said(app)[-1]
        assert "Two things are waiting" in line, line
        assert "card" in line and "rerun" in line.lower(), line
        # picking the card approves it and still leaves the offer
        assert run(app._typed_approval("yes 1", {"message_id": 2})) is True
        assert ev.is_set()
        assert json.loads(app.store.kv_get("rerun_offer", "[]")) == [3, 4]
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
