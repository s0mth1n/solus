"""A spent one-time link is never handed back, and "again" is not a re-show.

Two faces of one defect (issue #65). Measured on a real process: "save the
hdfc_netbanking password again" produced no model turn at all - the
artefact-resend route matched the bare "again", picked the earlier reply as
its target, and re-sent it verbatim, including an /s/ link that had already
been answered and whose page then says "Already answered".

So a reply carrying a one-time link is not an artefact the resend route may
pick, and "again" at the end of an imperative is the last word of a new ask,
not a request to show something again. The plain cases stay: a note he was
given is still re-shown when he asks for it.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app, turns_called  # noqa: E402

from stick.agent import CHAT_SESSION  # noqa: E402

LINK = "https://solus.example/s/AbCdEf1234567890"

# the reply he was actually given: the tool result for a secret he saved
WITH_LINK = (
    "I asked you for the hdfc_netbanking password with a one-time link, so "
    "the value never passes through the chat.\n"
    f"Save it here: {LINK}\n"
    "When it is saved I will fill it only on the hosts you approved, and "
    "nothing else is needed from you for this.")

# the same shape without a link: a note he was handed inline
NOTE = (
    "Here is the note for the landlord about the deposit.\n"
    "The flat was handed over on the 3rd and the deposit was 45,000.\n"
    "I have asked for it back within two weeks and named the account it "
    "should come to, so there is nothing else to add.")


def _seed(app, body, kind="note"):
    """Write a reply and mark it as an inline artefact, the way the app does
    at creation."""
    mid = app.store.add_message(CHAT_SESSION, "assistant", body)
    app._mark_inline_id(int(mid), kind)
    return mid


def run(c):
    return asyncio.run(c)


def test_a_reply_carrying_a_one_time_link_is_never_a_resend_target(tmp_path):
    app, _srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3})
    _seed(app, WITH_LINK)
    for ask in ("show me that again", "send that again", "open it again",
                "read that again"):
        assert app._resend_target(ask) is None, ask


def test_a_note_with_no_link_is_still_reshown(tmp_path):
    """The guard is the one-time link, not inline text in general."""
    app, _srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3})
    _seed(app, NOTE)
    got = app._resend_target("show me that again")
    assert got is not None and got.get("side") == "inline"


def test_an_imperative_ending_in_again_is_a_new_ask(tmp_path):
    """The case that started it: a new ask is not answered with the last
    reply. A note is seeded, so the old route had a target to pick."""
    app, _srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3})
    _seed(app, NOTE)
    assert app._resend_target("save the hdfc_netbanking password again") is None
    # and the words that do ask for a re-show still reach it
    assert app._resend_target("send the note again") is not None


def test_the_new_ask_reaches_a_model_turn(tmp_path):
    """End to end: the turn is answered by the model, not by the route."""
    app, srv = make_app(tmp_path, {"front": [{"content": "Saving it again."}] * 3})
    _seed(app, WITH_LINK)
    run(app.handle({"text": "save the hdfc_netbanking password again",
                    "message_id": 910}))
    assert sum(turns_called(srv).values()) >= 1
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert texts, "the turn said nothing"
    assert not any(LINK in str(t) for t in texts), texts
