"""The voice that answers speaks the language he used.

A fake TTS records what it was asked, so the assertion is on the request the
front door made (language, voice, text), not on a scripted reply.
"""
import asyncio
import types

from stick import tts
from test_core import make_app, run


def _app(tmp_path, reply, monkeypatch, engines=("edge",)):
    app, srv = make_app(tmp_path, {"front": [{"content": reply}]})
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k",
                                        base_url="", model="", name="groq")
    calls = []

    async def file_bytes(fid):
        return b"ogg-in"

    async def transcribe(b):
        return app._test_transcript
    async def synth(text, cfg, trace=None, voice=tts.DEFAULT_VOICE,
                    language="", want=None):
        calls.append({"text": text, "language": language, "voice": voice,
                      "want": dict(want or {})})
        return b"OggSaudio", "ogg"
    voices = []

    async def send_voice(a, ext="ogg", caption="", reply_to=None):
        voices.append((a, ext, caption, reply_to))
        app.tg.sent.append(("voice", caption))
        return True
    app.tg.file_bytes = file_bytes
    app.tg.send_voice = send_voice
    app._transcribe = transcribe
    monkeypatch.setattr(tts, "synthesize", synth)
    monkeypatch.setattr(tts, "engines", lambda cfg: list(engines))
    return app, srv, calls, voices


def _go(app, item):
    async def go():
        await app.handle(item)
        await asyncio.sleep(0.3)
    asyncio.run(asyncio.wait_for(go(), timeout=60))


def test_a_hinglish_note_is_answered_by_an_indian_english_voice(tmp_path,
                                                               monkeypatch):
    app, srv, calls, voices = _app(
        tmp_path, "Theek hai, Suresh ko paanch baje call karunga.", monkeypatch)
    app._test_transcript = "kal shaam ko paanch baje Suresh ko call karna hai"
    _go(app, {"voice_file_id": "v1", "message_id": 51, "text": ""})
    assert calls and calls[0]["language"] == "hinglish"
    assert calls[0]["voice"] == "en-IN-NeerjaNeural"
    assert voices and voices[0][2] == ""      # spoken, nothing written
    assert calls[0]["text"].startswith("Theek hai, Suresh ko paanch baje")
    srv.stop()


def test_a_hindi_note_gets_the_hindi_voice(tmp_path, monkeypatch):
    app, srv, calls, voices = _app(tmp_path, "ठीक है, पाँच बजे फ़ोन करूँगा।",
                                   monkeypatch)
    app._test_transcript = "कल शाम पाँच बजे सुरेश को फ़ोन करना है"
    _go(app, {"voice_file_id": "v2", "message_id": 52, "text": ""})
    assert calls[0]["language"] == "hi"
    assert calls[0]["voice"] == "hi-IN-SwaraNeural"
    srv.stop()


def test_an_english_note_still_gets_the_english_voice(tmp_path, monkeypatch):
    app, srv, calls, voices = _app(tmp_path, "Your flight is at six.",
                                   monkeypatch, engines=("local", "edge"))
    app._test_transcript = "what time is my flight"
    _go(app, {"voice_file_id": "v3", "message_id": 53, "text": ""})
    assert calls[0]["language"] == "en"
    assert calls[0]["voice"] == ""          # the local voice, not the Indian one
    srv.stop()


def test_no_installed_voice_can_speak_it_so_it_says_so(tmp_path, monkeypatch):
    app, srv, calls, voices = _app(tmp_path, "ठीक है, पाँच बजे फ़ोन करूँगा।",
                                   monkeypatch, engines=("local",))
    app._test_transcript = "कल शाम पाँच बजे सुरेश को फ़ोन करना है"
    _go(app, {"voice_file_id": "v4", "message_id": 54, "text": ""})
    assert voices == [] and calls == []
    said = [t for k, t in app.tg.sent if k == "text"]
    assert any("No installed voice can speak Hindi" in t for t in said), said
    assert any("पाँच बजे" in t for t in said)      # the text still arrives
    srv.stop()


def test_a_named_voice_is_honoured(tmp_path, monkeypatch):
    app, srv, calls, voices = _app(
        tmp_path, "Your flight is at six. I will call you at 7:40.", monkeypatch)
    app._test_transcript = "reply in a male voice, a bit slower"
    _go(app, {"voice_file_id": "v5", "message_id": 55, "text": ""})
    assert calls[0]["want"] == {"gender": "male", "speed": 0.8}
    assert calls[0]["voice"] == "en-IN-PrabhatNeural"
    srv.stop()


def test_a_spoken_summary_keeps_the_number(tmp_path, monkeypatch):
    long_ = ("Your flight is at 7:40 pm from gate C12. " + "More detail. " * 60)
    app, srv, calls, voices = _app(tmp_path, long_, monkeypatch)
    app._test_transcript = "what time is my flight"
    _go(app, {"voice_file_id": "v6", "message_id": 56, "text": ""})
    # voice+text would normally speak only the first sentence; the number
    # and the gate are in the reply, so the whole reply is spoken - in
    # pieces since #151, in order, all of it
    assert " ".join(c["text"] for c in calls).split() == long_.split()
    assert "7:40" in calls[0]["text"] and "C12" in calls[0]["text"]
    srv.stop()


def test_the_speak_tool_uses_the_voice_he_asked_for(tmp_path, monkeypatch):
    """The tool spoke in the default voice whatever he said, because only
    the text reply path read the ask (12-17)."""
    from stick import agent as AG
    from stick import tools as T
    app, srv, calls, voices = _app(tmp_path, "Your flight is at six.",
                                   monkeypatch)
    app._voice_lang = "en"
    app._voice_want = {"gender": "male", "speed": 0.8}
    tok = AG._TURN_TEXT.set("reply in a male voice, a bit slower")
    try:
        res = run(T._speak({"text": "Your flight is at six."}, None, app))
    finally:
        AG._TURN_TEXT.reset(tok)
        srv.stop()
    assert "sent as a voice note" in res, res
    assert calls[-1]["want"] == {"gender": "male", "speed": 0.8}, calls[-1]
    assert calls[-1]["voice"] == "en-IN-PrabhatNeural", calls[-1]


def test_a_voice_ask_with_no_named_voice_invents_none(tmp_path, monkeypatch):
    """He asked for a note, not for a particular voice: the default stands."""
    from stick import agent as AG
    from stick import tools as T
    app, srv, calls, voices = _app(tmp_path, "Your flight is at six.",
                                   monkeypatch, engines=("local", "edge"))
    app._voice_lang = "en"
    app._voice_want = {}
    tok = AG._TURN_TEXT.set("reply to me as a voice note please")
    try:
        res = run(T._speak({"text": "Your flight is at six."}, None, app))
    finally:
        AG._TURN_TEXT.reset(tok)
        srv.stop()
    assert "sent as a voice note" in res, res
    assert calls[-1]["want"] == {}, calls[-1]
    assert calls[-1]["voice"] == "", calls[-1]


def test_a_typed_ask_is_honoured(tmp_path, monkeypatch):
    """_voice_want is set only by the voice-note handler, so a typed ask was
    dropped: he typed "reply in a male voice, a bit slower" and the backstop
    spoke in the default voice (12-17)."""
    app, srv, calls, voices = _app(
        tmp_path, "Your flight is at six. I will call you at 7:40.", monkeypatch)
    try:
        _go(app, {"text": "reply in a male voice, a bit slower",
                  "message_id": 57})
    finally:
        srv.stop()
    assert calls, "nothing was synthesized"
    assert calls[0]["want"] == {"gender": "male", "speed": 0.8}, calls[0]
    assert calls[0]["voice"] == "en-IN-PrabhatNeural", calls[0]


def test_a_partial_typed_ask_keeps_the_voice_he_chose(tmp_path, monkeypatch):
    """It changes only what it names: "make it slower" is not a request for
    a different voice, and the male voice he asked for earlier stands."""
    app, srv, calls, voices = _app(
        tmp_path, "Your flight is at six. I will call you at 7:40.", monkeypatch)
    app._voice_lang = "en"
    app._voice_want = {"gender": "male"}
    try:
        _go(app, {"text": "reply as a voice note, make it slower",
                  "message_id": 58})
    finally:
        srv.stop()
    assert calls, "nothing was synthesized"
    assert calls[0]["want"] == {"gender": "male", "speed": 0.8}, calls[0]
    assert calls[0]["voice"] == "en-IN-PrabhatNeural", calls[0]
