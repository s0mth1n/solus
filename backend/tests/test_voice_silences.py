"""The voice path's silent doors: the places it can go quiet without going red.

Each test here pins one door that used to lose something with no trace and no
word to him. They drive the real front door with the real ogg fixture where
the path needs bytes, because a mocked upload is exactly what hides this class
of bug (main, 12-18).
"""
import asyncio
import os
import types

import pytest

from solus import asr
from test_core import make_app

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "voice")


def _app(tmp_path, script, monkeypatch):
    app, srv = make_app(tmp_path, script)
    spoken = []

    async def file_bytes(fid):
        with open(os.path.join(FIX, "en-flight.ogg"), "rb") as f:
            return f.read()

    async def send_voice(a, ext="ogg", caption="", reply_to=None):
        spoken.append(a)
        return True

    app.tg.file_bytes = file_bytes
    app.tg.send_voice = send_voice
    return app, srv, spoken


def _go(app, item):
    async def go():
        await app.handle(item)
        await asyncio.sleep(0.3)
    asyncio.run(asyncio.wait_for(go(), timeout=60))


def _texts(app):
    return [t[1] for t in app.tg.sent if t[0] == "text"]


def test_a_box_with_no_local_model_is_not_told_it_needs_a_key(tmp_path,
                                                             monkeypatch):
    """The reason has to name the piece that is missing. A box set to read
    notes locally and with no model was told to go and find a key: wrong
    thing, and it is the thing he cannot install."""
    app, srv, spoken = _app(tmp_path, {"front": [{"content": "ok"}]},
                            monkeypatch)
    app.cfg.asr = None
    app.cfg.asr_engine = "local"
    app.cfg.asr_local_dir = os.path.join(FIX, "no-such-model")
    monkeypatch.setenv("GROQ_API_KEY", "")
    _go(app, {"voice_file_id": "v1", "message_id": 71, "text": "",
              "voice_duration": 7, "voice_mime": "audio/ogg"})
    said = " ".join(_texts(app)).lower()
    assert "voice model" in said, said
    assert "key" not in said, said
    assert spoken == []
    srv.stop()


def test_a_long_note_that_could_not_be_split_says_it_may_be_cut_short(
        monkeypatch):
    """One upload of a 270 s note was measured carrying 57-75% of the words.
    A note past the split line that no splitter could cut is reported as
    possibly incomplete instead of as a clean whole."""
    async def fake_transcribe(data, cfg, **kw):
        return "half the words", None

    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    monkeypatch.setattr(asr, "split_ogg", lambda data, piece=0: [data])
    text, why, info = asyncio.run(
        asr.transcribe_note(b"OggS" + b"x" * 5000, None, seconds=300))
    assert text == "half the words" and why is None
    assert info.get("unsplit") is True
    line = asr.partial_line(info)
    assert "missed the end" in line
    # and a note that was read whole says nothing at all
    assert asr.partial_line({"split": False, "pieces": 1, "heard": 1}) == ""


def test_a_transliterator_that_returns_nothing_keeps_the_words(
        tmp_path, monkeypatch):
    """An empty return from the transliterator used to become an empty turn:
    the words were heard and echoed, then the model was asked about nothing."""
    app, srv, spoken = _app(tmp_path, {"front": [{"content": "ok"}]},
                            monkeypatch)
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")

    async def transcribe(b):
        return "kal paanch baje Suresh ko phone karna hai"

    app._transcribe = transcribe
    from solus import translit
    monkeypatch.setattr(translit, "to_latin", lambda t: "")
    seen = []
    real = app.trace

    def spy(event, **kw):
        seen.append(event)
        return real(event, **kw)

    app.trace = spy
    _go(app, {"voice_file_id": "v2", "message_id": 72, "text": "",
              "voice_duration": 7, "voice_mime": "audio/ogg"})
    assert "transliterator_empty" in seen, seen[-20:]
    srv.stop()


def _spy(app):
    seen = []
    real = app.trace

    def spy(event, **kw):
        seen.append(event)
        return real(event, **kw)

    app.trace = spy
    return seen


def _voice_item(mid):
    return {"voice_file_id": "v", "message_id": mid, "text": "",
            "voice_duration": 7, "voice_mime": "audio/ogg"}


def test_a_transliterator_that_raises_is_traced(tmp_path, monkeypatch):
    """The turn still runs on the raw transcript, so without the trace a box
    whose transliterator throws looks perfectly healthy while every Latin
    parser behind the turn reads nothing."""
    app, srv, spoken = _app(tmp_path, {"front": [{"content": "ok"}]},
                            monkeypatch)
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")

    async def transcribe(b):
        return "kal paanch baje Suresh ko phone karna hai"

    app._transcribe = transcribe
    from solus import translit

    def boom(text):
        raise RuntimeError("transliterator is broken")

    monkeypatch.setattr(translit, "to_latin", boom)
    seen = _spy(app)
    _go(app, _voice_item(81))
    assert "transliterator_failed" in seen, seen[-15:]
    srv.stop()


def test_a_language_detector_that_raises_is_traced(tmp_path, monkeypatch):
    """A Hinglish note answered in the English voice, with nothing saying
    why, is the shape this trace exists to end."""
    app, srv, spoken = _app(tmp_path, {"front": [{"content": "ok"}]},
                            monkeypatch)
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")

    async def transcribe(b):
        return "kal paanch baje Suresh ko phone karna hai"

    app._transcribe = transcribe
    from solus import tts

    def boom(text):
        raise RuntimeError("tts import is broken")

    monkeypatch.setattr(tts, "detect_language", boom)
    seen = _spy(app)
    _go(app, _voice_item(82))
    assert "voice_language_failed" in seen, seen[-15:]
    srv.stop()


def test_a_transport_with_no_voice_send_is_traced(tmp_path, monkeypatch):
    """The one channel where the mirror cannot happen at all. Without the
    trace it is indistinguishable from the policy choosing text."""
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Your flight lands at six tonight, and the hotel is "
                    "booked."}]}, monkeypatch)
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")

    async def transcribe(b):
        return "what time is my flight"

    app._transcribe = transcribe
    del app.tg.send_voice          # a transport that has no voice send
    seen = _spy(app)
    _go(app, _voice_item(83))
    assert "voice_no_transport" in seen, seen[-15:]
    assert spoken == []
    srv.stop()


def test_an_unreadable_group_sends_text(tmp_path, monkeypatch):
    """The costly direction is speaking into a room, so a group check that
    cannot be read is not permission to speak. A trace alone left the
    behaviour unchanged (main, 12-18)."""
    app, srv, spoken = _app(tmp_path, {"front": [
        {"content": "Your flight lands at six tonight, and the hotel is "
                    "booked."}]}, monkeypatch)
    app.cfg.asr = types.SimpleNamespace(api_key=lambda: "k", base_url="",
                                        model="", name="groq")

    async def transcribe(b):
        return "what time is my flight"

    app._transcribe = transcribe
    from solus import groups as _grp

    def boom():
        raise RuntimeError("the group table is unreadable")

    monkeypatch.setattr(_grp, "current", boom)
    seen = _spy(app)
    _go(app, _voice_item(84))
    assert "voice_group_check_failed" in seen, seen[-15:]
    assert spoken == [], "an unreadable group must never be spoken into"
    assert any("hotel" in t for t in _texts(app))     # the words still go
    srv.stop()


def test_a_split_note_says_it_was_read_in_parts(monkeypatch):
    """Every piece coming back is not every word: the split path recovered 50
    of 62 words on the note in docs/LONG-VOICE.md, so a clean split says it
    was read in parts rather than claiming a whole read."""
    async def fake_transcribe(data, cfg, **kw):
        return "some words came back", None

    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    monkeypatch.setattr(asr, "split_ogg", lambda data, piece=0: [b"a", b"b",
                                                                b"c"])
    text, why, info = asyncio.run(
        asr.transcribe_note(b"OggS" + b"x" * 5000, None, seconds=180))
    assert text and info["split"] is True and info["heard"] == info["pieces"]
    line = asr.partial_line(info)
    assert "3 parts" in line and "missing words" in line
    # and it is measurement, not apology
    assert "sorry" not in line.lower()
    # a short note still says nothing at all
    assert asr.partial_line({"split": False, "pieces": 1, "heard": 1}) == ""
