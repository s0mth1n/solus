"""A voice note that cannot be read, through the real front door.

The failure modes are the ones he can actually hit: silence, noise, a
language the service does not know, a file it refuses, a key it rejects, an
outage, a timeout, and a bug on our side. Every one of them has to end in a
short line he can read, which says the audio was the problem and asks for
text - never silence, and never a stack trace.
"""
import asyncio
import json
import os

import pytest

from solus import asr

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "voice")
NOTHING = "This must never be sent."


def _app(tmp_path, monkeypatch, blob=None, reply=NOTHING):
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": reply}]})
    app.cfg.asr = None
    app.cfg.asr_language = ""
    app.cfg.asr_prompt = ""
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    data = blob if blob is not None else open(
        os.path.join(FIX, "en-flight.ogg"), "rb").read()

    async def file_bytes(fid):
        return data
    app.tg.file_bytes = file_bytes
    return app, srv


def _go(app, item):
    async def go():
        await app.handle(item)
        await asyncio.sleep(0.3)
    asyncio.run(asyncio.wait_for(go(), timeout=60))


def _said(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _stub(monkeypatch, outcomes):
    """The provider's answer, scripted. outcomes: ('code', n) for an HTTP
    status, ('exc', Exception) for a transport failure, ('body', dict) for a
    real transcription answer. The last entry repeats."""
    calls = {"n": 0}

    async def post(url, headers, filename, blob, mime, model,
                   language="", prompt="", **kw):
        i = min(calls["n"], len(outcomes) - 1)
        calls["n"] += 1
        kind, val = outcomes[i]
        if kind == "exc":
            raise val
        if kind == "body":
            return 200, json.dumps(val).encode()
        return val, b'{"error":{"message":"x"}}'
    monkeypatch.setattr(asr, "_post", post)
    # the retry policy keeps its four attempts; the waits between them are
    # what a test must not sit through
    monkeypatch.setattr(asr, "BACKOFF", (0.0, 0.0, 0.0))
    return calls


def _note(mid=71):
    return {"voice_file_id": "v1", "message_id": mid, "text": "",
            "voice_mime": "audio/ogg", "voice_duration": 6}


@pytest.mark.parametrize("case,outcomes,words", [
    ("an outage", [("code", 503)], "did not answer"),
    ("a timeout", [("exc", TimeoutError("read timed out"))], "did not answer"),
    ("a rejected key", [("code", 401)], "key was rejected"),
    ("silence", [("body", {"text": "[Music]"})], "no words I could make out"),
    ("noise", [("body", {"text": "Thank you for watching."})],
     "no words I could make out"),
    ("a file it will not take", [("code", 400)], "the audio and not you"),
    ("a file too large for it", [("code", 413)], "the audio and not you"),
    ("a codec it cannot decode", [("code", 415)], "the audio and not you"),
    ("nothing it can read", [("code", 422)], "the audio and not you"),
])
def test_a_note_that_cannot_be_read_gets_a_line_he_can_act_on(
        tmp_path, monkeypatch, case, outcomes, words):
    app, srv = _app(tmp_path, monkeypatch)
    _stub(monkeypatch, outcomes)
    _go(app, _note())
    said = _said(app)
    srv.stop()
    assert said, f"{case}: he got nothing back"
    assert len(said) == 1, (case, said)      # one line, not a report
    assert words.lower() in said[0].lower(), (case, said)
    # it asks for text, or names what was heard - never a dead end
    assert "type" in said[0].lower() or "send it again" in said[0].lower(), \
        (case, said)
    assert NOTHING not in " ".join(said), case     # no invented turn


def test_a_broken_transcriber_is_his_note_unanswered_not_a_crash(
        tmp_path, monkeypatch):
    """The generic crash line says nothing about the note and does not ask
    him to type it, so a bug in the transcriber has to be caught where the
    note is read."""
    app, srv = _app(tmp_path, monkeypatch)
    _stub(monkeypatch, [("body", {"text": "unused"})])

    async def boom(ogg, cfg, **kw):
        raise RuntimeError("a bug in the wiring")
    monkeypatch.setattr(asr, "transcribe", boom)
    _go(app, _note(73))
    said = _said(app)
    srv.stop()
    assert said and "voice note" in said[0].lower(), said
    assert "type it for me" in said[0].lower(), said
    assert "broke on my side. try again?" not in said[0].lower(), said
    assert NOTHING not in " ".join(said)


def test_an_empty_file_is_not_sent_anywhere_and_says_so(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch, blob=b"")
    calls = _stub(monkeypatch, [("body", {"text": "unused"})])
    _go(app, _note(74))
    said = _said(app)
    srv.stop()
    assert calls["n"] == 0, "an empty file was uploaded"
    assert said and "got nothing" in said[0].lower(), said


def test_a_failed_voice_reply_still_arrives_as_text(tmp_path, monkeypatch):
    """The reply side: a voice reply that cannot be spoken must not be a
    reply that does not arrive."""
    from solus import tts
    app, srv = _app(tmp_path, monkeypatch, reply="Your flight is at six.")
    _stub(monkeypatch, [("body", {"text": "what time is my flight"})])

    async def no_speech(text, cfg, trace=None, voice=None, language="",
                        want=None):
        raise RuntimeError("the speech provider is down")
    monkeypatch.setattr(tts, "synthesize", no_speech)
    monkeypatch.setattr(tts, "engine", lambda cfg: "edge")
    monkeypatch.setattr(tts, "engines", lambda cfg: ["edge"])
    _go(app, _note(75))
    said = _said(app)
    srv.stop()
    assert any("Your flight is at six." in t for t in said), said
