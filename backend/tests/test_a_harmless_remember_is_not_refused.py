"""A harmless remember request is not refused as a secret, and a refused
secret is not asked for again (BUGS B16, 12-19).

B16 on the phone: a harmless "remember ..." got "Keep PINs and codes out of
chat. I won't save that." and then "Got it". Measured on f730a30 with the
fakes, two shapes were still live:

  1. "remember my pin code is 411001" - a PIN code is the Indian postal
     code - got exactly that reply, and the row WAS stored. The model wrote
     the refusal (prompts rule 5), and _drop_false_secret_refusal kept it
     because the bare word "pin" counted as proof the message carried a
     secret. The same held for a clinic's "token number" and for "secret
     santa". Each word is a credential word only when it names one.
  2. "remember my pin is 4321" was refused in code - right - and then the
     stated-not-stored check, which runs on the extraction, said "I did not
     keep what you told me about ... Say it again and I will." Refusal, then
     an invitation to type the PIN again.

What is pinned here is the property, not the wording: no refusal sentence
beside a row that was kept, a refusal kept wherever a credential really is
in the message, and no "say it again" after a secret was declined.
"""
import asyncio

import pytest

from test_core import make_app, run
from stick import agent as A

REFUSAL = "Keep PINs and codes out of chat. I won't save that."


def _refused(reply: str) -> bool:
    low = reply.lower()
    return "out of chat" in low or "won't save" in low


def _app(tmp_path, fact, extracted):
    return make_app(tmp_path, {
        "front": [{"tool_calls": [("remember", {"kind": "fact",
                                                "text": fact})]},
                  {"content": REFUSAL + " Got it, noted."}],
        "memory": [{"content": extracted}] * 4,
        "supersede": [{"content": "NONE"}] * 4,
        "quick": [{"content": "ok"}] * 4})


def _send(app, text, mid=1):
    async def go():
        await app.handle({"text": text, "message_id": mid, "chat_id": 555})
        await asyncio.sleep(0.4)
    run(asyncio.wait_for(go(), 30))


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _rows(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]


@pytest.mark.parametrize("text,fact", [
    ("remember my pin code is 411001", "pin code is 411001"),
    ("remember my token number at the clinic is 17",
     "token number at the clinic is 17"),
])
def test_a_harmless_remember_gets_no_refusal_beside_the_row(
        tmp_path, text, fact):
    app, srv = _app(tmp_path, fact, "fact: " + fact)
    app.cfg.auto_memory = True
    _send(app, text)
    said = _said(app)
    assert any(fact in r for r in _rows(app)), _rows(app)
    assert not any(_refused(s) for s in said), said
    assert any("Got it" in s for s in said), said
    srv.stop()


# The number-ish things he asks to keep. Each is something a person says
# about his life, and none of them lets anyone act as him.
HARMLESS = [
    "remember my desk phone extension is 4521",
    "remember my flight number is 6E 2134 on friday",
    "remember my pin code is 411001",
    "remember the PIN code of my hometown is 515001",
    "remember our pincode is 560 034",
    "remember my anniversary is 12/03/2019",
    "remember the order total was 12,999 rupees",
    "remember my hotel room number is 1204",
    "remember my locker is 42",
    "remember my token number at the clinic is 17",
    "remember we do secret santa every december",
]

# A credential in his message: the model's refusal is the truth and stays.
SECRETS = [
    "my pin is one two three four",           # spelled out, slips the regex
    "remember my atm pin 4321",
    "remember my upi pin code is 123456",     # a bank's pin, not a postcode
    "remember otp 829341",
    "remember my api key sk-abcdefghijklmnopqrstuv",
    "remember card 4111 1111 1111 1111",
    "remember my password hunter22",
    "remember my pin code is 411001 and my atm pin is 4321",
]


@pytest.mark.parametrize("text", HARMLESS)
def test_the_models_refusal_is_dropped_for_a_harmless_request(text):
    out = A._drop_false_secret_refusal(REFUSAL + " Got it.", text)
    assert not _refused(out), (text, out)
    assert "Got it" in out, out


@pytest.mark.parametrize("text", SECRETS)
def test_the_models_refusal_stands_when_a_credential_is_there(text):
    out = A._drop_false_secret_refusal(REFUSAL, text)
    assert _refused(out), (text, out)


@pytest.mark.parametrize("text", [
    "remember my pin is 4321",
    "my card number is 4111 1111 1111 1111 at 6pm",
])
def test_a_declined_secret_is_not_asked_for_again(tmp_path, text):
    app, srv = make_app(tmp_path, {
        "front": [{"content": "MODEL ANSWER"}] * 4,
        "memory": [{"content": "NOTHING"}] * 4,
        "quick": [{"content": "ok"}] * 4})
    app.cfg.auto_memory = True
    _send(app, text)
    said = _said(app)
    assert _rows(app) == [], _rows(app)
    assert any("won't store" in s.lower() for s in said), said
    low = " ".join(said).lower()
    assert "say it again" not in low and "did not keep" not in low \
        and "did not make it into memory" not in low, said
    srv.stop()
