"""He asks to be answered by voice and the turn answers in text.

Measured on the real turn: speak is in FRONT_TOOLS, tts.engine() returns
"edge" on this box, his sentence matches the same _VOICE_ASK the tool uses,
and the turn still sent text with no voice note. The tool was offered and not
chosen, so the answer is a backstop rather than more prompting (12-17).
"""

import asyncio

from test_core import make_app
from solus import tts as TTS

ASK = "reply to me as a voice note please"


def _app(tmp_path, answer="MODEL ANSWER"):
    app, srv = make_app(tmp_path, {"front": [{"content": answer}] * 6,
                                   "worker": [{"content": "done"}] * 4})
    spoken, texts = [], []
    orig_send = app.tg.send

    async def send(t, *a, **k):
        texts.append(str(t))
        return await orig_send(t, *a, **k)

    async def voice(audio, ext="ogg", caption="", reply_to=None):
        spoken.append(len(audio))
        return True
    app.tg.send = send
    # FakeTG has no voice method at all: adding one is what makes the
    # backstop reachable in a test, and its absence is why nothing caught
    # this before (12-17)
    app.tg.send_voice = voice
    return app, srv, spoken, texts


def _drive(app, text=ASK):
    asyncio.run(app.handle({"text": text, "message_id": 960}))
    asyncio.run(asyncio.sleep(0.4))


def test_a_voice_ask_is_answered_by_voice_once(tmp_path, monkeypatch):
    async def fake(text, cfg, trace=None, **kw):
        return (b"AUDIO", "mp3")
    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv, spoken, texts = _app(tmp_path)
    try:
        _drive(app)
    finally:
        srv.stop()
    assert spoken == [5], spoken            # exactly once
    assert not [t for t in texts if "MODEL ANSWER" in t], (
        "the same words went out as text beside the voice note", texts)


def test_a_turn_that_already_spoke_is_not_spoken_again(tmp_path, monkeypatch):
    async def fake(text, cfg, trace=None, **kw):
        return (b"AUDIO", "mp3")
    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv, spoken, texts = _app(tmp_path)
    # the turn spoke: recorded against the message it answered, not a flag
    app._note_spoke(960)
    try:
        _drive(app)
    finally:
        srv.stop()
    assert spoken == [], spoken


def test_an_empty_reply_is_not_spoken(tmp_path, monkeypatch):
    async def fake(text, cfg, trace=None, **kw):
        return (b"AUDIO", "mp3")
    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv, spoken, texts = _app(tmp_path, answer="")
    try:
        _drive(app)
    finally:
        srv.stop()
    assert spoken == [], spoken


def test_no_engine_still_answers_in_text(tmp_path, monkeypatch):
    monkeypatch.setattr(TTS, "engines", lambda cfg: [])
    app, srv, spoken, texts = _app(tmp_path)
    try:
        _drive(app)
    finally:
        srv.stop()
    assert spoken == [], spoken
    assert [t for t in texts if "MODEL ANSWER" in t], texts


def test_a_synthesis_that_returns_nothing_still_sends_the_text(
        tmp_path, monkeypatch):
    """Silence is the failure this lane exists to prevent: no audio means
    the words go out as text, not nothing at all."""
    async def fake(text, cfg, trace=None, **kw):
        return None
    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv, spoken, texts = _app(tmp_path)
    try:
        _drive(app)
    finally:
        srv.stop()
    assert spoken == [], spoken
    assert [t for t in texts if "MODEL ANSWER" in t], texts


def test_a_synthesis_that_raises_traces_and_still_sends_the_text(
        tmp_path, monkeypatch):
    async def fake(text, cfg, trace=None, **kw):
        raise RuntimeError("tts down")
    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv, spoken, texts = _app(tmp_path)
    traced = []
    orig = app.trace
    app.trace = lambda name, **kw: (traced.append(name), orig(name, **kw))[1]
    try:
        _drive(app)
    finally:
        srv.stop()
    assert spoken == [], spoken
    assert "voice_backstop_failed" in traced, traced
    assert [t for t in texts if "MODEL ANSWER" in t], texts


def test_the_notes_extension_is_the_engines_not_a_hardcoded_ogg(
        tmp_path, monkeypatch):
    """synthesize returns (bytes, ext). The backstop passed that tuple to the
    transport with a hardcoded "ogg", so against the real engine the upload
    was refused and the note never arrived - the fakes returning bare bytes
    are what hid it (12-17)."""
    async def fake(text, cfg, trace=None, **kw):
        return (b"AUDIO", "mp3")
    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv, spoken, texts = _app(tmp_path)
    calls = []

    async def voice(audio, ext="ogg", caption="", reply_to=None):
        calls.append((audio, ext))
        return True
    app.tg.send_voice = voice
    try:
        _drive(app)
    finally:
        srv.stop()
    assert calls == [(b"AUDIO", "mp3")], calls
