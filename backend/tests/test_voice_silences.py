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
