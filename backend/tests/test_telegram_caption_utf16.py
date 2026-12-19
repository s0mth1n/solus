"""Captions are measured the way Telegram measures them (12-19).

The cap was `caption[:1000]` in Python characters. Telegram's caption limit
is 1024 UTF-16 code units, so a caption heavy in emoji (two units each) went
over and the API refused the whole file with a 400; and on a long plain
caption the cut silently dropped the tail. The caption now fits in units,
never splits a character, and anything past the cap follows as a text
message instead of disappearing.
"""

import asyncio
import json

from solus.msgshape import utf16
from solus.telegram import Telegram

EMOJI = "\U0001f600"          # astral: one Python char, two UTF-16 units


def run(c):
    return asyncio.run(c)


def _tg(fail=()):
    tg = Telegram("tok", [42])
    calls = []

    async def post(method, **kw):
        calls.append((method, kw))
        if method in fail:
            raise RuntimeError("Bad Request: wrong file")
        return {"message_id": len(calls)}
    tg._post = post
    return tg, calls


def _caption_of(method, kw):
    if method == "sendMediaGroup":
        return json.loads(kw["data"]["media"])[0].get("caption", "")
    return kw["data"].get("caption", "")


def _texts(calls):
    return [kw["json"]["text"] for m, kw in calls if m == "sendMessage"]


def _norm(s):
    # the cut happens at a space where it can, and a word-free run of emoji
    # is cut between characters: compare the words, not the spacing
    # and the ellipsis that joins the two halves is ours, not the caption's
    return "".join(s.replace("\u2026", "").split())


# 700 emoji are 700 chars (under the old 1000-char cut) but 1400 units
EMOJI_CAPTION = EMOJI * 700 + " and the words after them matter too"
LONG_CAPTION = " ".join(f"word{i}" for i in range(400))     # ~3.1k chars


def _check(calls, method, caption):
    (media,) = [(m, kw) for m, kw in calls if m == method]
    head = _caption_of(*media)
    assert utf16(head) <= 1024, utf16(head)
    # never half a character: the head re-encodes cleanly
    head.encode("utf-16-le").decode("utf-16-le")
    rest = _texts(calls)
    assert rest, "the caption's tail was dropped instead of sent"
    # media first, then the rest of its caption
    assert [m for m, _ in calls].index(method) < \
        [m for m, _ in calls].index("sendMessage")
    assert _norm(head + " " + " ".join(rest)) == _norm(caption)


def test_document_caption_fits_in_utf16_and_keeps_its_tail(tmp_path):
    p = tmp_path / "report.pdf"
    p.write_bytes(b"%PDF-1.4")
    for caption in (EMOJI_CAPTION, LONG_CAPTION):
        tg, calls = _tg()
        assert run(tg.send_document(str(p), caption)) is True
        _check(calls, "sendDocument", caption)
        run(tg.close())


def test_photo_caption_fits_in_utf16_and_keeps_its_tail(tmp_path):
    p = tmp_path / "shot.png"
    p.write_bytes(b"\x89PNG")
    tg, calls = _tg()
    assert run(tg.send_photo(str(p), EMOJI_CAPTION)) is True
    _check(calls, "sendPhoto", EMOJI_CAPTION)
    run(tg.close())


def test_voice_caption_fits_in_utf16_and_keeps_its_tail():
    tg, calls = _tg()
    assert run(tg.send_voice(b"OggS", caption=LONG_CAPTION)) is True
    _check(calls, "sendVoice", LONG_CAPTION)
    run(tg.close())


def test_album_caption_fits_in_utf16_and_keeps_its_tail(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(b"\x89PNG")
    tg, calls = _tg()
    assert run(tg.send_album([str(p)], caption=EMOJI_CAPTION)) is True
    _check(calls, "sendMediaGroup", EMOJI_CAPTION)
    run(tg.close())


def test_a_short_caption_is_untouched(tmp_path):
    p = tmp_path / "report.pdf"
    p.write_bytes(b"%PDF-1.4")
    tg, calls = _tg()
    # 512 emoji are exactly 1024 units: at the cap, not over it
    cap = EMOJI * 512
    assert run(tg.send_document(str(p), cap)) is True
    assert [m for m, _ in calls] == ["sendDocument"]
    assert calls[0][1]["data"]["caption"] == cap
    run(tg.close())


def test_a_file_that_failed_keeps_its_tail_queued_behind_it(tmp_path):
    """A failed upload rides the outbox; the tail of its caption is queued
    right behind it, so the retry delivers both, in order."""
    p = tmp_path / "report.pdf"
    p.write_bytes(b"%PDF-1.4")
    tg, calls = _tg(fail={"sendDocument"})
    assert run(tg.send_document(str(p), LONG_CAPTION)) is False
    kinds = [(i.get("kind"), i) for i in tg._outbox]
    assert [k for k, _ in kinds] == ["doc", "text"], kinds
    doc, rest = kinds[0][1], kinds[1][1]
    assert utf16(doc["caption"]) <= 1024
    assert _norm(doc["caption"] + " " + rest["text"]) == _norm(LONG_CAPTION)
    run(tg.close())


def test_a_queued_file_from_an_older_build_delivers_its_tail_too(tmp_path):
    """An outbox item saved before this fix carries its whole caption: when
    it lands from the queue, the caption fits and the rest is queued after
    it rather than cut off."""
    p = tmp_path / "report.pdf"
    p.write_bytes(b"%PDF-1.4")
    tg, calls = _tg()
    item = {"kind": "doc", "path": str(p), "name": "report.pdf",
            "caption": LONG_CAPTION}
    assert run(tg._deliver_item(item)) is True
    (doc,) = [kw for m, kw in calls if m == "sendDocument"]
    assert utf16(doc["data"]["caption"]) <= 1024
    rest = [i["text"] for i in tg._outbox if i.get("kind") == "text"]
    assert rest, "the tail of a queued caption was dropped"
    assert _norm(doc["data"]["caption"] + rest[0]) == _norm(LONG_CAPTION)
    run(tg.close())
