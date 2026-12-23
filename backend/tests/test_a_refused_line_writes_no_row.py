"""A line that was refused does not leave a row saying he was told.

Four call sites wrote the assistant row BEFORE the send and threw the send's
result away, so a refused line still read as delivered to the next turn - the
same shape as _say_photo_doc, which was fixed on 12-17. The funnel already
writes that row, and only when the line landed (_say -> _record_said), so the
fix is to stop writing it twice: one writer, after the send result is known.

Sites covered here: the image-refused and image-unfetched lines, the no-vision
line, the rejected-provider line (all in the photo turn), the two "Any time"
lines for a bare thanks, the parked turn's retry, the handback-orphan line, and
the document lane's memory-import and unreadable-file lines.

THE RULE FOR THE NEXT PERSON ADDING A LINE HERE: do not write the assistant row
yourself. _say does it, and only when the line landed. A new line needs a send,
not a send and a row - the row-before-send shape is what made a refused line
read as delivered at every one of these sites.
"""

import asyncio

from test_core import make_app
from test_vision import _ask_photo, _eyes, _png, _wired


def _rows(app, needle=""):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE session='chat' "
        "AND role='assistant'").fetchall() if needle in r["content"]]


def _refuse(app, needle):
    orig = app._say

    async def maybe_refusing(text, *a, **k):
        if needle in str(text):
            return 0                      # the transport refused it
        return await orig(text, *a, **k)

    app._say = maybe_refusing


def _no_vision(tmp_path, refuse):
    from stick.llm import NoVisionProvider
    app, srv = _wired(tmp_path, {"front": [{"content": "unused"}] * 3})
    _eyes(app)

    async def _no_eyes(*a, **k):
        raise NoVisionProvider()

    app.llm.chat = _no_eyes
    if refuse:
        _refuse(app, "can't read images")
    try:
        _ask_photo(app, _png(tmp_path))
        rows = _rows(app, "can't read images")
    finally:
        srv.stop()
    return rows


def test_a_refused_no_vision_line_writes_no_row(tmp_path):
    assert _no_vision(tmp_path, refuse=True) == [], (
        "a refused 'no reader' line was written as a row he was told")


def test_a_no_vision_line_that_lands_writes_exactly_one_row(tmp_path):
    rows = _no_vision(tmp_path, refuse=False)
    assert len(rows) == 1, rows


def _thanks(tmp_path, refuse):
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}] * 3,
                                   "worker": [{"content": "done"}]})
    if refuse:
        _refuse(app, "Any time")
    try:
        asyncio.run(app.handle({"text": "thanks", "message_id": 1}))
        rows = _rows(app, "Any time")
    finally:
        srv.stop()
    return rows


def test_a_refused_thanks_line_writes_no_row(tmp_path):
    assert _thanks(tmp_path, refuse=True) == [], (
        "a refused 'Any time' line was written as a row he was told")


def test_a_thanks_line_that_lands_writes_exactly_one_row(tmp_path):
    rows = _thanks(tmp_path, refuse=False)
    assert len(rows) == 1, rows


def _queued(tmp_path, refuse):
    """A parked turn that comes back with no reader: the wait ends with a line."""
    from stick.llm import NoVisionProvider
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}] * 3,
                                   "worker": [{"content": "done"}]})
    app._queue_base_delay = 0

    async def _no_eyes(*a, **k):
        raise NoVisionProvider()

    app._front_turn = _no_eyes
    if refuse:
        _refuse(app, "can't read images")
    try:
        asyncio.run(app._queued_retry("look at this", "F1", 7, attempt=1))
        rows = _rows(app, "can't read images")
    finally:
        srv.stop()
    return rows


def test_a_refused_queued_retry_line_writes_no_row(tmp_path):
    assert _queued(tmp_path, refuse=True) == [], (
        "a refused line from the parked turn was written as a row he was told")


def test_a_queued_retry_line_that_lands_writes_exactly_one_row(tmp_path):
    rows = _queued(tmp_path, refuse=False)
    assert len(rows) == 1, rows


def _orphans(tmp_path, refuse):
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}] * 3,
                                   "worker": [{"content": "done"}]})
    # (id, tool, ts, on_a_card): the card is part of the record now, because
    # the boot line says which kind of piece it was (12-19)
    app._handback_orphans = lambda: [(1, "send_person", 100, True)]
    if refuse:
        _refuse(app, "no ending recorded")
    try:
        asyncio.run(app._say_handback_orphans())
        rows = _rows(app, "no ending recorded")
        _k = "hb_orphan:1:send_person:100"
        marked = [_k] if app.store.kv_get(_k) else []
    finally:
        srv.stop()
    return rows, marked


def test_a_refused_handback_orphan_line_writes_no_row_and_marks_nothing(
        tmp_path):
    rows, marked = _orphans(tmp_path, refuse=True)
    assert rows == [], (
        "a refused orphan line was written as a row he was told: %r" % (rows,))
    assert marked == [], (
        "an orphan was marked as said on a line that never went out: %r"
        % (marked,))


def test_a_handback_orphan_line_that_lands_writes_one_row_and_marks_it(
        tmp_path):
    rows, marked = _orphans(tmp_path, refuse=False)
    assert len(rows) == 1, rows
    assert marked, "a delivered orphan line did not mark the orphan"


# ---- the document lane's two lines --------------------------------------
#
# A file he sends is read before anything is said, and the two lines that can
# come out of that - the memory-import count and the "I can't read this file"
# reason - used to write their row before the send. The funnel writes it now,
# when the line landed, and his own user row still goes in either way: it did
# arrive.


def _doc(app, monkeypatch, extracted="", why=""):
    import stick.agent as agent_mod

    async def file_bytes(fid):
        return b"%PDF-1.4 not really a pdf"

    app.tg.file_bytes = file_bytes
    monkeypatch.setattr(agent_mod.docread, "read_document",
                        lambda path: (extracted, {}))
    monkeypatch.setattr(agent_mod.docread, "unreadable_reason",
                        lambda ex: why)
    app._arm_wait_note = lambda *a, **k: None


def _doc_turn(tmp_path, monkeypatch, refuse, extracted="", why=""):
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}] * 3,
                                   "worker": [{"content": "done"}]})
    _doc(app, monkeypatch, extracted=extracted, why=why)
    if refuse:
        _refuse(app, "Memory import" if extracted else "couldn't read")
    try:
        asyncio.run(app._handle_inner(
            {"document_file_id": "D1", "document_name": "bill.pdf",
             "message_id": 5, "text": ""}))
        rows = _rows(app)
    finally:
        srv.stop()
    return rows


EXPORT = "# Stick memory export\n\n- [fact] he lives in exampletown\n"


def test_a_refused_memory_import_line_writes_no_row(tmp_path, monkeypatch):
    rows = _doc_turn(tmp_path, monkeypatch, refuse=True, extracted=EXPORT)
    assert not any("Memory import" in r for r in rows), rows


def test_a_memory_import_line_that_lands_writes_one_row(tmp_path, monkeypatch):
    rows = _doc_turn(tmp_path, monkeypatch, refuse=False, extracted=EXPORT)
    assert len([r for r in rows if "Memory import" in r]) == 1, rows


def test_a_refused_unreadable_file_line_writes_no_row(tmp_path, monkeypatch):
    rows = _doc_turn(tmp_path, monkeypatch, refuse=True, extracted="",
                     why="it is a scan with no text in it")
    assert not any("couldn't read" in r for r in rows), rows


def test_an_unreadable_file_line_that_lands_writes_one_row(tmp_path,
                                                           monkeypatch):
    rows = _doc_turn(tmp_path, monkeypatch, refuse=False, extracted="",
                     why="it is a scan with no text in it")
    assert len([r for r in rows if "couldn't read" in r]) == 1, rows
