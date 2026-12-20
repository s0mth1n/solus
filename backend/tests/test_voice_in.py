"""Voice in, through the real front door, with recorded fixtures.

The audio under tests/fixtures/voice is real speech encoded the way Telegram
hands it over (ogg/opus); recorded.json holds what Groq's whisper returned
for each file. The transcription service is the only stand-in: everything
else - the download, the caps, the upload fields, the echo, the turn - is
the live path.
"""
import asyncio
import importlib.util
import json
import os

import pytest

from solus import asr

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "voice")
RECORDED = json.load(open(os.path.join(FIX, "recorded.json"), encoding="utf-8"))


def _app(tmp_path, reply, monkeypatch):
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": reply}]})
    # the default path, not an `asr:` block: a Groq key he already holds is
    # what a deployed box has, and it is the path the Hinglish hint is on
    app.cfg.asr = None
    app.cfg.asr_language = ""
    app.cfg.asr_prompt = ""
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    seen = {}

    def fixture(name):
        path = os.path.join(FIX, name + ".ogg")
        blob = open(path, "rb").read()

        async def file_bytes(fid):
            return blob
        return file_bytes

    def stub(body, code=200):
        async def post(url, headers, filename, blob, mime, model,
                       language="", prompt="", **kw):
            seen["url"], seen["model"] = url, model
            seen["language"], seen["prompt"] = language, prompt
            seen["mime"], seen["filename"] = mime, filename
            seen["bytes"] = len(blob)
            return code, json.dumps(body).encode() if isinstance(body, dict) \
                else body
        monkeypatch.setattr(asr, "_post", post)
    return app, srv, seen, fixture, stub


def _go(app, item):
    async def go():
        await app.handle(item)
        await asyncio.sleep(0.4)
    asyncio.run(asyncio.wait_for(go(), timeout=60))


def _said(app):
    return [t for k, t in app.tg.sent if k == "text"]


def test_english_note_is_answered_and_the_words_that_matter_are_shown(
        tmp_path, monkeypatch):
    app, srv, seen, fixture, stub = _app(
        tmp_path, "Calling Suresh tomorrow at 7:40 pm about the invoice.",
        monkeypatch)
    app.tg.file_bytes = fixture("en-flight")
    stub({"text": RECORDED["en-flight"]["heard"]})
    _go(app, {"voice_file_id": "v1", "message_id": 41, "text": "",
              "voice_mime": "audio/ogg", "voice_duration": 7})
    said = _said(app)
    heard = [t for t in said if t.startswith("Heard: ")]
    assert heard, said
    assert "Suresh" in heard[0] and "7.40" in heard[0]
    assert any("Calling Suresh" in t for t in said)      # the turn answered
    # the request this code builds: the Hinglish hint, no forced language
    assert seen["prompt"] == asr.PROMPT_HINGLISH
    assert seen["language"] == ""
    assert seen["mime"] == "audio/ogg" and seen["filename"] == "voice.ogg"
    assert seen["bytes"] == os.path.getsize(os.path.join(FIX, "en-flight.ogg"))
    srv.stop()


def test_hinglish_note_keeps_its_words_and_is_shown(tmp_path, monkeypatch):
    app, srv, seen, fixture, stub = _app(
        tmp_path, "Theek hai, Suresh ko paanch baje call karunga.", monkeypatch)
    app.tg.file_bytes = fixture("hinglish-call")
    stub({"text": RECORDED["hinglish-call"]["heard"]})
    _go(app, {"voice_file_id": "v2", "message_id": 42, "text": "",
              "voice_mime": "audio/ogg", "voice_duration": 6})
    said = _said(app)
    heard = [t for t in said if t.startswith("Heard: ")]
    assert heard and "Suresh" in heard[0]
    # the transcript the turn acts on is the Hinglish one, not an English
    # rewrite of it
    assert any("paanch" in t or "panch" in t for t in said)
    assert any("paanch baje call" in t for t in said)
    srv.stop()


def test_a_note_with_no_name_or_number_is_not_echoed(tmp_path, monkeypatch):
    app, srv, seen, fixture, stub = _app(
        tmp_path, "It is warm and clear today.", monkeypatch)
    app.tg.file_bytes = fixture("en-flight")
    stub({"text": "what is the weather like today"})
    _go(app, {"voice_file_id": "v3", "message_id": 43, "text": "",
              "voice_mime": "audio/ogg"})
    assert not [t for t in _said(app) if t.startswith("Heard: ")]
    assert any("warm and clear" in t for t in _said(app))
    srv.stop()


def test_a_transcript_with_no_words_says_so_and_answers_nothing(
        tmp_path, monkeypatch):
    app, srv, seen, fixture, stub = _app(
        tmp_path, "This must never be sent.", monkeypatch)
    app.tg.file_bytes = fixture("en-flight")
    stub({"text": "[Music]"})
    _go(app, {"voice_file_id": "v4", "message_id": 44, "text": "",
              "voice_mime": "audio/ogg"})
    said = _said(app)
    assert any(asr.plain("no_speech") in t for t in said), said
    assert not any("must never be sent" in t for t in said)
    srv.stop()


def test_a_rejected_key_says_so_and_invents_nothing(tmp_path, monkeypatch):
    app, srv, seen, fixture, stub = _app(
        tmp_path, "This must never be sent.", monkeypatch)
    app.tg.file_bytes = fixture("en-flight")
    stub({"error": {"message": "bad key"}}, code=401)
    _go(app, {"voice_file_id": "v5", "message_id": 45, "text": "",
              "voice_mime": "audio/ogg"})
    said = _said(app)
    assert any(asr.plain("auth") in t for t in said), said
    assert not any("must never be sent" in t for t in said)
    srv.stop()


def test_the_transcript_is_recorded_against_the_message(tmp_path, monkeypatch):
    import json as _json
    app, srv, seen, fixture, stub = _app(
        tmp_path, "Calling Suresh tomorrow.", monkeypatch)
    app.tg.file_bytes = fixture("en-flight")
    stub({"text": RECORDED["en-flight"]["heard"]})
    _go(app, {"voice_file_id": "v6", "message_id": 46, "text": "",
              "voice_mime": "audio/ogg", "voice_duration": 7})
    rows = app.store.db.execute(
        "SELECT detail FROM audit WHERE actor='voice' AND action='transcript'"
    ).fetchall()
    assert rows, "the transcript was not recorded"
    rec = _json.loads(rows[-1]["detail"])
    assert rec["message_id"] == 46
    assert "Suresh" in rec["heard"] and rec["chars"] > 10
    assert "Suresh" in rec["words_that_matter"]
    srv.stop()


def test_a_real_voice_note_in_answers_with_a_voice_note_out(tmp_path,
                                                            monkeypatch):
    """Both ways in one turn, with real audio: the ogg he sent is transcribed
    through the live upload path, the transcript is what the turn acts on, and
    the answer comes back as a voice note rather than a file to hunt for."""
    from solus import tts
    app, srv, seen, fixture, stub = _app(
        tmp_path, "Calling Suresh tomorrow at 7:40 pm about the invoice.",
        monkeypatch)
    app.tg.file_bytes = fixture("en-flight")
    stub({"text": RECORDED["en-flight"]["heard"]})
    voices, spoken = [], []

    async def send_voice(audio, ext, caption="", reply_to=None):
        voices.append((audio, ext, caption, reply_to))
        return 9001

    async def fake_synth(text, cfg, trace=None,
                         voice=tts.DEFAULT_VOICE, language="", want=None):
        spoken.append(text)
        return b"OggS-fake-opus", "ogg"
    app.tg.send_voice = send_voice
    monkeypatch.setattr(tts, "synthesize", fake_synth)
    monkeypatch.setattr(tts, "engine", lambda cfg: "edge")
    monkeypatch.setattr(tts, "engines", lambda cfg: ["edge"])
    _go(app, {"voice_file_id": "v1", "message_id": 51, "text": "",
              "voice_mime": "audio/ogg", "voice_duration": 7})
    assert seen.get("bytes"), "the real audio never reached the transcriber"
    assert voices, "no voice note came back for a voice note in"
    assert voices[0][1] == "ogg"
    assert spoken and "Suresh" in spoken[0]
    srv.stop()


@pytest.mark.skipif(
    importlib.util.find_spec("indic_transliteration") is None,
    reason="needs indic-transliteration (requirements.txt): the Devanagari "
           "transcript cannot reach the turn as Latin without it")
def test_a_devanagari_transcript_reaches_the_turn_as_latin(tmp_path,
                                                           monkeypatch):
    """The one that would catch a wiring mistake: a real voice note, the
    transcript in Devanagari (what an Indian accent produces), driven through
    the real voice handler, and the turn that runs is on Latin while the line
    he sees keeps what was said."""
    from solus import translit
    deva = ("कल दोपहर तीन बजे प्रिया को पूने के ओफिस में मिलना है, "
            "इनवॉइस ले आना.")
    app, srv, seen, fixture, stub = _app(tmp_path, "ok.", monkeypatch)
    app.tg.file_bytes = fixture("en-flight")
    stub({"text": deva})
    turns = []

    async def capture(text, reply_to=None):
        turns.append(text)
        return None
    app._front_turn = capture
    _go(app, {"voice_file_id": "v1", "message_id": 71, "text": "",
              "voice_mime": "audio/ogg", "voice_duration": 6})
    assert turns, "the voice handler never reached a turn"
    turn = turns[0]
    assert not translit.has_devanagari(turn), turn      # Latin for the parsers
    assert "priy" in turn.lower() and "baje" in turn.lower()
    assert "kal" in turn.split() and "dopahar" in turn.split()
    said = _said(app)
    assert any(deva.strip()[:10] in t for t in said), said   # he sees what was said
    # and the date reaches the turn already worked out: the prompt the front
    # door builds from that transcript names the day "kal" means and the
    # hour he gave, so the model copies it instead of counting in Hindi
    from datetime import timedelta
    from solus import dates as _dates
    sys_ = app._front_messages(turn)[0]["content"]
    tomorrow = app._local_now().date() + timedelta(days=1)
    assert f'"kal" = {_dates.fmt(tomorrow)} 15:00' in sys_, sys_[-800:]
    srv.stop()
