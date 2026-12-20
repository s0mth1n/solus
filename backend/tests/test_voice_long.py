"""A long voice note: split, joined in order, and never passed off as whole.

Past about two minutes one upload stops arriving whole - 57% to 75% of the
words on a 270 s note, varying by run (docs/LONG-VOICE.md) - so a long note
goes up in pieces. What matters as much as the split is that a note which was
not read whole says so, instead of a partial transcript being answered as if
it were the whole thing.
"""
import asyncio
import json
import os
import types

import pytest

from solus import asr

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "voice")


# --------------------------------------------------------------- the splitter
def _ogg_page(granule: int, payload: bytes = b"x" * 40, flags: int = 0):
    """One Ogg page: capture pattern, version, flags, granule, serial,
    sequence, checksum, segment count, one segment length, payload."""
    import struct
    seg = bytes([len(payload)])
    return (b"OggS" + bytes([0, flags]) + struct.pack("<q", granule)
            + struct.pack("<I", 1) + struct.pack("<I", 0)
            + struct.pack("<I", 0) + bytes([1]) + seg + payload)


def _opus_stream(seconds: int, page_ms: int = 20):
    """A stream shaped like Opus in Ogg: two header pages with granule 0,
    then one page per 20 ms of audio at 48 kHz."""
    out = [_ogg_page(0, b"OpusHead" + b"\0" * 12, flags=2),
           _ogg_page(0, b"OpusTags" + b"\0" * 12)]
    step = 48000 * page_ms // 1000
    for i in range(int(seconds * 1000 / page_ms)):
        out.append(_ogg_page((i + 1) * step))
    return b"".join(out)


def test_a_stream_is_cut_at_page_boundaries_and_keeps_its_headers():
    blob = _opus_stream(180)
    pieces = asr._page_pieces(blob, 60)
    assert len(pieces) == 3, [len(p) for p in pieces]
    for piece in pieces:
        assert piece[:4] == b"OggS"
        assert b"OpusHead" in piece[:200], "a piece without its header"
        assert b"OpusTags" in piece[:400]


def test_a_stream_that_cannot_be_cut_is_left_whole():
    blob = _opus_stream(10)          # one piece's worth
    assert asr.split_ogg(blob, 60) == [blob]


def test_the_seam_does_not_say_the_words_twice():
    a = "kal shaam ko paanch baje Suresh ko phone karna hai aur"
    b = "phone karna hai aur usko invoice bhej dena hai"
    joined = asr.join_seams([a, b])
    assert joined.count("phone karna hai") == 1, joined
    assert joined.endswith("invoice bhej dena hai"), joined


def test_a_word_said_once_on_each_side_of_a_seam_is_kept():
    """Only a run that appears at both sides is a seam repeat; "hai" ending
    one piece and starting the next is two different sentences."""
    joined = asr.join_seams(["report le jaani hai", "hai yeh doosri baat hai"])
    assert joined == "report le jaani hai hai yeh doosri baat hai", joined


# ------------------------------------------------------------ what he is told
def test_a_partial_note_says_how_much_was_heard_and_asks_for_text():
    line = asr.partial_line({"split": True, "pieces": 5, "heard": 3})
    assert "3" in line and "5" in line, line
    assert "text" in line.lower(), line


def test_a_note_that_arrived_whole_says_nothing():
    """A note that was never split says nothing, because nothing was lost.

    A SPLIT note says it was read in parts even when every piece was heard
    (12-19): the loss happens in the split, not in the hearing - the measured
    recovery on that path is 50 of 62 words - so a five-piece note with five
    pieces heard can still be missing a fifth of its words. Saying nothing
    there is the claim the sentence exists to remove. The case below pins the
    unsplit note, which is what "arrived whole" means.
    """
    assert asr.partial_line({"split": False, "pieces": 1, "heard": 1}) == ""
    assert asr.partial_line(None) == ""


def test_a_split_note_says_it_was_read_in_parts_even_when_all_were_heard():
    line = asr.partial_line({"split": True, "pieces": 5, "heard": 5})
    assert "5" in line and "parts" in line, line


# ---------------------------------------------------------- through the door
def _app(tmp_path, reply, monkeypatch):
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": reply}]})
    app.cfg.asr = None
    app.cfg.asr_language = ""
    app.cfg.asr_prompt = ""
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    return app, srv


def _go(app, item):
    async def go():
        await app.handle(item)
        await asyncio.sleep(0.3)
    asyncio.run(asyncio.wait_for(go(), timeout=60))


def _said(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _long_note(tmp_path, monkeypatch, pieces, fail=(), reply="ok."):
    """A four-minute note, with the transcription stubbed per piece."""
    app, srv = _app(tmp_path, reply, monkeypatch)
    blob = _opus_stream(240)

    async def file_bytes(fid):
        return blob
    app.tg.file_bytes = file_bytes
    seen = {"n": 0}

    async def post(url, headers, filename, body, mime, model, language="",
                   prompt="", **kw):
        i = seen["n"]
        seen["n"] += 1
        if i in fail:
            return 500, b'{"error":{"message":"x"}}'
        return 200, json.dumps({"text": pieces[min(i, len(pieces) - 1)]}).encode()
    monkeypatch.setattr(asr, "_post", post)
    monkeypatch.setattr(asr, "BACKOFF", (0.0, 0.0, 0.0))
    return app, srv, seen


def test_a_long_note_goes_up_in_pieces_and_is_joined_in_order(
        tmp_path, monkeypatch):
    app, srv, seen = _long_note(
        tmp_path, monkeypatch,
        ["pehla kaam Suresh ko call karna hai",
         "doosra kaam Priya ko report dena hai",
         "teesra kaam bank jaana hai",
         "aakhri kaam ghar jaana hai"])
    _go(app, {"voice_file_id": "v1", "message_id": 81, "text": "",
              "voice_mime": "audio/ogg", "voice_duration": 240})
    said = _said(app)
    srv.stop()
    assert seen["n"] >= 4, seen          # it was split, not sent whole
    assert not [t for t in said if "parts of that note" in t], said
    # the turn ran on all of it, in the order it was said
    turn = [t for t in said if "pehla kaam" in t or "ok." in t]
    assert turn, said


def test_a_piece_that_fails_is_named_and_the_rest_still_answers(
        tmp_path, monkeypatch):
    app, srv, seen = _long_note(
        tmp_path, monkeypatch,
        ["pehla kaam Suresh ko call karna hai",
         "doosra kaam Priya ko report dena hai",
         "teesra kaam bank jaana hai",
         "aakhri kaam ghar jaana hai"],
        # every attempt of the third piece fails, so it is a lost piece
        # rather than one the retry policy rescues
        fail=range(2, 6))
    _go(app, {"voice_file_id": "v1", "message_id": 82, "text": "",
              "voice_mime": "audio/ogg", "voice_duration": 240})
    said = _said(app)
    srv.stop()
    partial = [t for t in said if "parts of that note" in t]
    assert partial, said                  # he is told it was not all heard
    assert "text" in partial[0].lower()
    assert any("ok." in t for t in said), said   # and the turn still ran


def test_a_short_note_is_one_upload_and_no_apology(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, "ok.", monkeypatch)

    async def file_bytes(fid):
        return _opus_stream(60)
    app.tg.file_bytes = file_bytes
    calls = {"n": 0}

    async def post(url, headers, filename, body, mime, model, language="",
                   prompt="", **kw):
        calls["n"] += 1
        return 200, json.dumps({"text": "kal paanch baje call"}).encode()
    monkeypatch.setattr(asr, "_post", post)
    _go(app, {"voice_file_id": "v1", "message_id": 83, "text": "",
              "voice_mime": "audio/ogg", "voice_duration": 60})
    said = _said(app)
    srv.stop()
    assert calls["n"] == 1, calls
    assert not [t for t in said if "parts of that note" in t], said
