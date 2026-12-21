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
    """What goes out for a reply, including the three things that stay
    written even when the note came in as speech (main, 12-18): a card, a
    link or a code, and a one-line acknowledgement."""
    answer, ack = "Your flight lands at six tonight.", "Done, it is booked."
    long_ = "Sentence here. " * 40
    assert tts.policy(None, True, answer) == "voice"     # the way he spoke
    assert tts.policy("on", True, answer) == "voice"
    assert tts.policy("on", False, answer) == "text"     # typed in
    assert tts.policy("on", False, long_) == "text"      # still typed in
    assert tts.policy("off", True, answer) == "text"
    assert tts.policy("always", False, answer) == "voice"   # he asked for it
    assert tts.policy("always", True, long_) == "voice"
    assert tts.policy("on", True, long_) == "voice"
    assert tts.policy("on", True, "") == "text"
    assert tts.policy("always", True, "```\ncode\n```") == "text"
    assert tts.policy("always", True, "a | b | c\n" * 5) == "text"
    # a number is spoken AND written: it cannot be copied from a voice note
    assert tts.policy("on", True, "Booked for 7:40 pm.") == "voice+text"
    # a link and a code are written only: a spoken "a link" is worse than
    # the text beside it, and a code read aloud cannot be used
    assert tts.policy("on", True, "Here: https://x.example/a") == "text"
    assert tts.policy("on", True, "The code is AB12CD34.") == "text"
    # a card is read, never heard
    assert tts.policy("on", True, answer, is_card=True) == "text"
    # and a bare ack costs more to listen to than to read
    assert tts.policy("on", True, ack) == "text"
    assert tts.policy(None, True, ack) == "text"
    assert tts.policy("always", True, ack) == "text"
    assert tts.policy("on", True, ack, has_file=True) == "text"


def test_ack_and_copy_are_narrow():
    """The detectors that keep a real answer from being read as an ack, or a
    plain sentence from being read as a code."""
    assert tts.is_ack("Done, it is booked.")
    assert tts.is_ack("Ok.")
    assert not tts.is_ack("Booked for 7:40 pm.")          # a time he needs
    assert not tts.is_ack("Done - Suresh confirmed it.")   # a name
    assert not tts.is_ack("Done. " + "Then the rest of it. " * 8)  # too long
    assert tts.carries_copy("Here: https://x.example/a")
    assert tts.carries_copy("Your code is AB12CD34")
    assert not tts.carries_copy("Booked for 7:40 pm.")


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
    import sys
    # the host is pinned, not measured: with edge_tts installed this cfg is a
    # two-engine host, and the assert used to pass only because engines()[0]
    # was keyed (12-17). engine() now reports the engine a reply would use.
    monkeypatch.setitem(sys.modules, "edge_tts", None)
    cfg = types.SimpleNamespace(tts=P("sk-1"))
    assert tts.engines(cfg) == ["keyed"] and tts.engine(cfg) == "keyed"
    cfg = types.SimpleNamespace(tts=P(""))        # configured, no key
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

    async def fake_synth(text, cfg, trace=None, voice=tts.DEFAULT_VOICE,
                         language="", want=None):
        synth_calls.append(text)
        return (audio, "ogg") if audio else None
    monkeypatch.setattr(tts, "synthesize", fake_synth)
    monkeypatch.setattr(tts, "engine", lambda cfg: "edge")
    monkeypatch.setattr(tts, "engines", lambda cfg: ["edge"])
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
    assert len(voices) == 1 and voices[0][2] == ""     # spoken, nothing written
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


def test_a_long_voice_reply_is_spoken_whole(tmp_path, monkeypatch):
    long_ = "Your flight is at six. " + "Gate details and a long list. " * 30
    app, srv, voices, synth = _voice_app(tmp_path, long_, monkeypatch)
    _go(app, {"voice_file_id": "v1", "message_id": 13, "text": ""})
    # spoken whole, never a gist: the notes say what the text would have said.
    # Since #151 a long reply is several notes, made and sent one at a time,
    # so "whole" is the pieces joined in order - not one call (this asserted
    # a single synthesize call, which is also what cut the reply at
    # SPOKEN_MAX and dropped the rest in silence).
    assert len(synth) > 1
    assert " ".join(synth).split() == long_.split()
    assert synth[0].startswith("Your flight is at six.")
    assert len(voices) == len(synth)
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
    # F (12-21) took /voice off the chat path. "turn voice off" is the phrase
    # table's own entry (agent._SETTING_WORDS) and writes through
    # settings.apply - the same function set_setting calls - so the setting,
    # not a command, is what the first half drives.
    _go(app, {"text": "turn voice off", "message_id": 20})
    assert app.store.kv_get("voice_out") == "off"
    assert any("Voice replies is now off" in t for k, t in app.tg.sent)
    _go(app, {"voice_file_id": "v1", "message_id": 21, "text": ""})
    assert voices == []
    # "always" has no plain phrase yet (the table carries on/off only), so the
    # third mode goes through the kept handler. Filed as a gap with the
    # /retry one rather than invented here.
    run(app._command("/voice always", {"message_id": 22}))
    assert app.store.kv_get("voice_out") == "always"
    srv.stop()


# ---- 2026-12-16: a local voice, a long typed reply, and the speak tool ----
def test_speech_text_keeps_numbers_and_drops_markup():
    t = tts.speech_text(
        "## Booked\n\n**Done** for 7:40 pm - gate `C12`.\n"
        "- see [the page](https://x.example/a)\n- 4,850 rupees\n"
        "```\ncode()\n```\n\U0001F44D")
    assert "Booked" in t and "Done" in t
    assert "7:40" in t and "4,850" in t      # the frontend reads these itself
    assert "```" not in t and "code()" not in t
    assert "https://" not in t and "the page" in t
    assert "*" not in t and "\U0001F44D" not in t


def test_a_typed_reply_never_gets_a_voice_note():
    long_ = "Your flight is at six. " + "Gate details and a long list. " * 30
    short = "Done, it is booked."
    answer = "Your flight lands at six tonight."
    assert tts.policy("on", False, short) == "text"
    assert tts.policy(None, False, short) == "text"
    assert tts.policy("on", False, long_) == "text"    # length is not an ask
    assert tts.policy("off", False, long_) == "text"
    assert tts.policy("always", False, short) == "text"    # an ack stays written
    assert tts.policy("always", False, answer) == "voice"  # this one he asked for


def _fake_voice_dir(tmp_path):
    d = tmp_path / "tts"
    d.mkdir()
    for name in ("duration_predictor.int8.onnx", "text_encoder.int8.onnx",
                 "vector_estimator.int8.onnx", "vocoder.int8.onnx",
                 "tts.json", "unicode_indexer.bin", "voice.bin"):
        (d / name).write_bytes(b"x")
    return d


def test_local_engine_is_found_and_is_the_keyless_one(tmp_path, monkeypatch):
    import sys
    d = _fake_voice_dir(tmp_path)
    monkeypatch.setitem(sys.modules, "sherpa_onnx", types.ModuleType("sherpa_onnx"))
    monkeypatch.setitem(sys.modules, "edge_tts", None)
    cfg = types.SimpleNamespace(tts=None, data_dir=str(tmp_path),
                                voice_local_dir="", voice_style=0,
                                voice_speed=1.0)
    assert tts.local_files(str(d)) is not None
    assert tts.local_ready(cfg)
    assert tts.engines(cfg) == ["local"] and tts.engine(cfg) == "local"
    # an explicit keyed block is the owner's choice and goes first
    cfg.tts = types.SimpleNamespace(base_url="https://x/v1", model="m",
                                    api_key=lambda: "sk-1")
    assert tts.engines(cfg) == ["keyed", "local"]
    # a folder with a file missing is not a voice
    (d / "vocoder.int8.onnx").unlink()
    assert not tts.local_ready(cfg) and tts.local_files(str(d)) is None


def test_local_engine_makes_ogg_and_a_failure_falls_through(monkeypatch):
    class FakeAudio:
        sample_rate = 22050
        samples = [0.0, 0.5, -0.5, 1.0]
    class FakeTts:
        def generate(self, text, sid=0, speed=1.0):
            assert text and sid == 0 and speed == 1.0
            return FakeAudio()
    monkeypatch.setattr(tts, "_load", lambda folder: FakeTts())
    monkeypatch.setattr(tts, "to_opus", lambda wav: b"OggS" + wav[:4])
    cfg = types.SimpleNamespace(tts=None, data_dir="/nope", voice_local_dir="/v",
                                voice_style=0, voice_speed=1.0)
    monkeypatch.setattr(tts, "engines", lambda c: ["local"])
    got = asyncio.run(tts.synthesize("Done for 7:40.", cfg))
    assert got and got[1] == "ogg" and got[0].startswith(b"OggS")

    def boom(wav):
        raise RuntimeError("no opus encoder on this host")
    monkeypatch.setattr(tts, "to_opus", boom)
    lines = []
    assert asyncio.run(tts.synthesize("Done.", cfg,
                                      trace=lambda *a, **k: lines.append(k))) is None
    assert lines and "opus" in lines[0]["error"]
    assert asyncio.run(tts.synthesize("Done.", cfg)) is None      # never raises


def test_wav_bytes_is_a_real_wav():
    import io, wave
    class FakeAudio:
        sample_rate = 8000
        samples = [0.0, 0.25, -0.25]
    blob = tts.wav_bytes(FakeAudio())
    with wave.open(io.BytesIO(blob)) as w:
        assert w.getframerate() == 8000 and w.getnchannels() == 1
        assert w.getnframes() == 3


def test_speak_tool_only_when_his_message_asks(tmp_path, monkeypatch):
    from solus import agent as ag, tools
    app, srv, voices, synth = _voice_app(
        tmp_path, "Your flight is at six.", monkeypatch)
    ctx = types.SimpleNamespace(is_worker=False)

    async def call(text, his_words):
        tok = ag._TURN_TEXT.set(his_words)
        try:
            return await tools._speak({"text": text}, ctx, app)
        finally:
            ag._TURN_TEXT.reset(tok)

    out = run(call("Your flight is at six.", "what time is my flight"))
    assert out.startswith("error: his message does not ask for voice")
    assert voices == []
    out = run(call("Your flight is at six.", "read that out to me"))
    assert out.startswith("sent as a voice note")
    assert len(voices) == 1 and voices[0][0] == b"OggSaudio"
    assert app._voice_turn == app._current_msg_id or app._voice_turn is None
    srv.stop()


def test_a_voice_note_from_the_tool_is_not_sent_twice(tmp_path, monkeypatch):
    app, srv, voices, synth = _voice_app(
        tmp_path, "Your flight is at six.", monkeypatch)
    app._voice_turn = 31
    assert run(app._speak_reply("Your flight is at six.", 31)) is False
    assert voices == []
    app._voice_turn = 30                       # another turn's note
    app.store.kv_set("voice_out", "always")    # a typed reply that speaks
    assert run(app._speak_reply("Your flight is at six.", 31)) is True
    assert len(voices) == 1
    srv.stop()
