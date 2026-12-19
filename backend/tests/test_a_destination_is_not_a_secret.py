"""A number he typed as a destination is not a credential.

Measured on main 2cd39db0: "Open Messages and send the text test to
+919000000001" was refused before the model, in 17ms, by the day-fact memory
guard's secret check (agent._day_fact -> tools.looks_secret), because a
twelve-digit run without spaces matched the flat card-ish pattern. Phone control
by number was unusable for the one message shape it exists for.

These drive app.handle - the turn, not the function - because the defect was the
turn dying, not looks_secret returning a bool.
"""
import asyncio

import pytest

from test_core import make_app

ANSWER = "on it, sending that now"


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": ANSWER}]})
    return app, srv


def _said(app):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]


def _turn(tmp_path, text):
    app, srv = _app(tmp_path)
    try:
        asyncio.run(asyncio.wait_for(
            app.handle({"text": text, "message_id": 7}), 30))
        return _said(app)
    finally:
        srv.stop()


# ---- destinations get through ---------------------------------------------

@pytest.mark.parametrize("text", [
    "Open Messages and send the text test to +919000000001",
    "text +919000000001 that I am running late",
    "text +447911123456 saying I am late",
    "send it to +49 30 12345678",
])
def test_a_number_he_typed_as_a_destination_reaches_the_model(tmp_path, text):
    said = _turn(tmp_path, text)
    assert said, "the turn answered nothing at all"
    assert said[-1] == ANSWER, said


# ---- credentials are still refused before the model -----------------------

@pytest.mark.parametrize("text", [
    "my card number 4111 1111 1111 1111 expires on friday",
    "my aadhaar is 1234 5678 9012",
])
def test_a_credential_still_never_reaches_the_model(tmp_path, text):
    said = _turn(tmp_path, text)
    assert said, "the turn said nothing"
    assert ANSWER not in said, said
    assert "won't store that" in said[-1], said


@pytest.mark.parametrize("text,kind", [
    ("my card number 4111 1111 1111 1111 expires on friday", "a card number"),
    ("my aadhaar is 1234 5678 9012", "a 12-digit identity number"),
    # a MISTYPED card is the moment the number is most likely to end up
    # somewhere it should not, so Luhn decides the name and not the refusal
    ("my card number 4111 1111 1111 1112 expires on friday",
     "a long number that looks like an account or card"),
])
def test_the_refusal_names_what_it_saw(tmp_path, text, kind):
    """It always said "a card number", including about an identity number and
    about a phone number (12-17)."""
    said = _turn(tmp_path, text)
    assert kind in said[-1], said


def test_a_key_is_scrubbed_and_the_turn_continues(tmp_path):
    """The other credential strategy, which already existed: a key-shaped value
    is replaced before anything is stored (redact.scrub_ingest), so the turn
    answers instead of dying. Pinned here because the two strategies are the
    reason the turn-level refusal is not the only one."""
    said = _turn(tmp_path, "the api key is sk-abcdefghijklmnop1234, keep it safe")
    assert said[-1] == ANSWER, said
