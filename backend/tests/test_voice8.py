"""Survey 8: voice replies. Policy matrix, chunking, engine choice,
Telegram sendVoice payload, and the real path: voice note in -> voice out,
TTS failure -> plain text."""
import asyncio
import types

from solus import tts
from solus.telegram import Telegram
from test_core import make_app, run


def test_chunks_never_split_words_and_respect_size():
    text = ("Alpha beta gamma. " * 300).strip()
    parts = tts.chunks(text, 200)
    assert all(len(p) <= 200 for p in parts)
    assert " ".join(parts).replace("  ", " ") == text
    assert tts.chunks("short") == ["short"]
    assert tts.chunks("") == []
    assert tts.chunks("x" * 50, 20)[0] == "x" * 20      # one giant token


def test_policy_matrix():
    short, long_ = "Done, it is booked.", "Sentence here. " * 40
    assert tts.policy(None, True, short) == "voice"
    assert tts.policy("on", True, short) == "voice"
    assert tts.policy("on", False, short) == "text"          # typed in
    assert tts.policy("off", True, short) == "text"
    assert tts.policy("always", False, short) == "voice"
    assert tts.policy("always", True, long_) == "voice+text"
    assert tts.policy("on", True, long_) == "voice+text"
    assert tts.policy("on", True, "") == "text"
    assert tts.policy("always", True, "```\ncode\n```") == "text"
    assert tts.policy("always", True, "a | b | c\n" * 5) == "text"


def test_one_liner_is_short_and_ends_clean():
    t = ("Your flight is at six. " + "More detail follows here. " * 30)
    assert tts.one_liner(t) == "Your flight is at six."
    nopunct = "word " * 200
    o = tts.one_liner(nopunct)
    assert len(o) <= tts.ONE_LINER + 1 and o.endswith(".")


def test_engine_selection(monkeypatch):
    class P:
        base_url = "https://x/v1"
        model = "m"

        def __init__(self, k):
            self.k = k

        def api_key(self):
            return self.k
    cfg = types.SimpleNamespace(tts=P("sk-1"))
    assert tts.engine(cfg) == "keyed"
    cfg = types.SimpleNamespace(tts=P(""))        # configured, no key
    import sys
    monkeypatch.setitem(sys.modules, "edge_tts", None)   # not installed
    assert tts.engine(cfg) is None
    monkeypatch.setitem(sys.modules, "edge_tts", types.ModuleType("edge_tts"))
    assert tts.engine(cfg) == "edge"
    assert tts.engine(types.SimpleNamespace(tts=None)) == "edge"


def test_telegram_send_voice_payload(monkeypatch):
    tg = Telegram.__new__(Telegram)
    tg.chat_id = 7
    tg._thread_id = None
    seen = {}

    async def post_quiet(method, **kw):
        seen["m"], seen["kw"] = method, kw
        return {"message_id": 5}
    monkeypatch.setattr(tg, "_post_quiet", post_quiet, raising=False)
    monkeypatch.setattr(tg, "_threaded", lambda d: d, raising=False)
    ok = run(tg.send_voice(b"OggSxx", "ogg", caption="hi there", reply_to=9))
    assert ok and seen["m"] == "sendVoice"
    assert seen["kw"]["data"]["caption"] == "hi there"
    assert seen["kw"]["data"]["reply_to_message_id"] == "9"
    name, blob = seen["kw"]["files"]["voice"]
    assert name == "voice.ogg" and blob == b"OggSxx"
    assert run(tg.send_voice(b"", "ogg")) is False


def _voice_app(tmp_path, reply, monkeypatch, audio=b"OggSaudio"):
    script = {"front": [{"content": reply}]}
    app, srv = make_app(tmp_path, script)
    voices = []

    async def send_voice(a, ext="ogg", caption="", reply_to=None):
        voices.append((a, ext, caption, reply_to))
        app.tg.sent.append(("voice", caption))
        return True

    async def file_bytes(fid):
        return b"ogg-in"

    async def transcribe(b):
        return "what time is my flight"
    app.tg.send_voice = send_voice
    app.tg.file_bytes = file_bytes
    app._transcribe = transcribe
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k")
    synth_calls = []

    async def fake_synth(text, cfg, trace=None, voice=tts.DEFAULT_VOICE):
        synth_calls.append(text)
        return (audio, "ogg") if audio else None
    monkeypatch.setattr(tts, "synthesize", fake_synth)
    monkeypatch.setattr(tts, "engine", lambda cfg: "edge")
    return app, srv, voices, synth_calls


def _go(app, item):
    async def go():
        await app.handle(item)
        await asyncio.sleep(0.3)
    run(asyncio.wait_for(go(), timeout=60))


def test_voice_note_in_gets_voice_out(tmp_path, monkeypatch):
    app, srv, voices, synth = _voice_app(
        tmp_path, "Your flight is at six.", monkeypatch)
    _go(app, {"voice_file_id": "v1", "message_id": 11, "text": ""})
    assert len(voices) == 1 and voices[0][2] == "Your flight is at six."
    assert voices[0][3] == 11 and synth == ["Your flight is at six."]
    assert not [1 for k, t in app.tg.sent if k == "text"
                and "flight is at six" in t]       # no duplicate text
    srv.stop()


def test_typed_message_stays_text(tmp_path, monkeypatch):
    app, srv, voices, synth = _voice_app(
        tmp_path, "Your flight is at six.", monkeypatch)
    # a flight question with no city in it now gets the app's clarifying
    # question ("Which city are you flying from?") before any model turn, so
    # this test's subject - a TYPED message gets a text reply and no voice -
    # is measured with a message that does not trip that short-circuit
    _go(app, {"text": "read that back to me", "message_id": 12})
    assert voices == [] and synth == []
    assert any("flight is at six" in t for k, t in app.tg.sent)
    srv.stop()


def test_long_reply_is_one_liner_plus_full_text(tmp_path, monkeypatch):
    long_ = "Your flight is at six. " + "Gate details and a long list. " * 30
    app, srv, voices, synth = _voice_app(tmp_path, long_, monkeypatch)
    _go(app, {"voice_file_id": "v1", "message_id": 13, "text": ""})
    assert synth == ["Your flight is at six."]
    texts = [t for k, t in app.tg.sent if k == "text"]
    assert any(t.strip() == long_.strip() for t in texts)
    srv.stop()


def test_tts_failure_falls_back_to_text(tmp_path, monkeypatch):
    app, srv, voices, synth = _voice_app(
        tmp_path, "Your flight is at six.", monkeypatch, audio=None)
    _go(app, {"voice_file_id": "v1", "message_id": 14, "text": ""})
    assert voices == []
    assert any("flight is at six" in t for k, t in app.tg.sent)
    srv.stop()


def test_voice_command_sets_mode_and_off_silences(tmp_path, monkeypatch):
    app, srv, voices, synth = _voice_app(
        tmp_path, "Your flight is at six.", monkeypatch)
    _go(app, {"text": "/voice off", "message_id": 20})
    assert app.store.kv_get("voice_out") == "off"
    assert any("Voice replies: off" in t for k, t in app.tg.sent)
    _go(app, {"voice_file_id": "v1", "message_id": 21, "text": ""})
    assert voices == []
    _go(app, {"text": "/voice always", "message_id": 22})
    assert app.store.kv_get("voice_out") == "always"
    srv.stop()
