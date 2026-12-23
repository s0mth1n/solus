"""An ack that could not be sent is not an ack he received.

The approved-card ack used to send its line and then record the message id
unconditionally. If the send was refused, the id was in _approval_acked_mids
anyway: the reply path then dropped the model's answer as a paraphrase of an
ack he never got, and the never-silent guards stood down on the same set. A
schedule that WAS created, and nothing said about it.

These tests drive the real schedule_gated with a transport that refuses the
ack line, and assert what he is told.
"""

import asyncio

from evals.env import Env

ASK = "and every morning summarize the news at 9am"


async def _with_app(fn):
    env = Env()
    app = env.build([])
    await env.start()
    try:
        return await fn(env, app)
    finally:
        try:
            await env.stop()
        except Exception:                                  # noqa: BLE001
            pass


def _is_ack(text) -> bool:
    """Whether a line is a schedule acknowledgement (#287, 12-21).

    A one-shot still says "Reminder set for ...", and a repeating job now says
    "Schedule #N set - every day, next ...". These tests are about whether an
    ack that was refused is recorded as delivered, not about which words the
    ack uses, so they recognise both forms rather than pinning one.
    """
    t = str(text)
    return t.startswith("Reminder set for") or t.startswith("Schedule #")


def _drive(monkeypatch, refuse: bool):
    async def go():
        async def inner(env, app):
            from stick.agent import _TURN_TEXT

            orig = app._say
            sent = []

            async def maybe_refusing(text, *a, **k):
                sent.append(str(text))
                if refuse and _is_ack(text):
                    return 0                  # the transport refused it
                return await orig(text, *a, **k)

            monkeypatch.setattr(app, "_say", maybe_refusing)
            tok = _TURN_TEXT.set(ASK)
            try:
                out = await asyncio.wait_for(
                    app.schedule_gated("daily 09:00", "summarize the news",
                                       None), 20)
            finally:
                _TURN_TEXT.reset(tok)
            return (out, set(app.__dict__.get("_approval_acked_mids") or ()),
                    list(getattr(app, "_app_notes", [])), sent,
                    [r["text"] for r in app.store.schedules_all()])
        return await _with_app(inner)
    return asyncio.run(go())


def test_a_refused_ack_is_not_recorded_as_delivered(monkeypatch):
    out, mids, notes, sent, rows = _drive(monkeypatch, refuse=True)
    assert rows == ["summarize the news"], rows
    assert "scheduled" in str(out), out
    assert any(_is_ack(s) for s in sent), sent
    assert mids == set(), (
        "a refused ack was recorded as delivered, so the reply path will drop "
        "the model's answer as a repeat of something he never got: %r" % (mids,))


def test_a_refused_ack_does_not_tell_the_model_to_stay_silent(monkeypatch):
    """The same defect from his side: with the ack refused and the model told
    to reply NOTHING, a schedule that exists is one he never hears about."""
    _out, _mids, notes, _sent, _rows = _drive(monkeypatch, refuse=True)
    assert not any("NOTHING" in n for n in notes), notes


def test_an_ack_that_lands_is_still_recorded_and_still_silences(monkeypatch):
    """The control, so the fix cannot pass by never recording anything."""
    out, mids, notes, sent, rows = _drive(monkeypatch, refuse=False)
    assert rows == ["summarize the news"], rows
    assert "scheduled" in str(out), out
    assert any(_is_ack(s) for s in sent), sent
    assert mids, "a delivered ack was not recorded"
    assert any("NOTHING" in n for n in notes), notes
