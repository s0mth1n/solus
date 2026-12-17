"""The voice note leaves through the funnel, and its words are guarded
before they are spoken.

Measured on current main (12-17): tests/test_outgoing.py's bypass scan found
agent.py::_voice_backstop::send_voice, because the backstop called the
transport directly. Routing it is half the fix - _say never sees these words
(the note replaces the text), so a backstop that only changed the call would
still speak whatever the model wrote, with no guard having read it. A voice
note cannot be edited after it is sent.
"""
import asyncio

from test_core import make_app, run
from solus import tts as TTS

ASK = "reply to me as a voice note please"
RAW = "Task #42 is done. The project scores 52 out of 100."


def _app(tmp_path, answer=RAW):
    app, srv = make_app(tmp_path, {"front": [{"content": answer}] * 6,
                                   "worker": [{"content": "done"}] * 4})
    state = {"spoken": [], "texts": [], "voice": 0, "synthesized": []}
    orig_send = app.tg.send

    async def send(t, *a, **k):
        state["texts"].append(str(t))
        return await orig_send(t, *a, **k)

    async def voice(audio, ext="ogg", caption="", reply_to=None):
        state["voice"] += 1
        state["spoken"].append(len(audio))
        return True

    app.tg.send = send
    app.tg.send_voice = voice
    return app, srv, state


def _drive(app, text=ASK):
    asyncio.run(app.handle({"text": text, "message_id": 980}))
    asyncio.run(asyncio.sleep(0.4))


def test_the_spoken_words_have_been_through_the_guards(tmp_path, monkeypatch):
    heard = []

    async def fake(text, cfg, trace=None):
        heard.append(text)
        return b"AUDIO"

    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv, state = _app(tmp_path)
    try:
        _drive(app)
    finally:
        srv.stop()
    assert heard, "nothing was synthesized"
    said = heard[0]
    # the fabricated id and the wrong score are what the model wrote; the
    # guards are what he hears instead
    assert "#42" not in said, said
    assert "52 out of 100" not in said, said
    assert "not from a run" in said, said
    assert state["spoken"] == [5], state["spoken"]


def test_the_voice_send_is_the_funnels_not_the_transports(tmp_path,
                                                          monkeypatch):
    async def fake(text, cfg, trace=None):
        return b"AUDIO"

    monkeypatch.setattr(TTS, "synthesize", fake)
    app, srv, state = _app(tmp_path)
    calls = []
    real = app._say_voice

    async def spy(audio, ext="ogg", caption="", guard_key=None, **kw):
        calls.append((len(audio), ext, kw.get("reply_to")))
        return await real(audio, ext, caption, guard_key, **kw)

    app._say_voice = spy
    try:
        _drive(app)
    finally:
        srv.stop()
    assert calls == [(5, "ogg", 980)], calls
    assert state["voice"] == 1, state["voice"]


def test_a_failed_synthesis_still_sends_the_guarded_text(tmp_path,
                                                         monkeypatch):
    async def boom(text, cfg, trace=None):
        raise RuntimeError("edge is down")

    monkeypatch.setattr(TTS, "synthesize", boom)
    app, srv, state = _app(tmp_path)
    traces = []
    app.trace = (lambda name, **kw: traces.append(name)) if not hasattr(
        app, "trace") else app.trace
    try:
        _drive(app)
    finally:
        srv.stop()
    assert state["voice"] == 0, state["voice"]
    assert [t for t in state["texts"] if "not from a run" in t], state["texts"]
    assert not [t for t in state["texts"] if "52 out of 100" in t], state["texts"]
