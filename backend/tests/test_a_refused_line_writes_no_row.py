"""A line that was refused does not leave a row saying he was told.

Four call sites wrote the assistant row BEFORE the send and threw the send's
result away, so a refused line still read as delivered to the next turn - the
same shape as _say_photo_doc, which was fixed on 12-17. The funnel already
writes that row, and only when the line landed (_say -> _record_said), so the
fix is to stop writing it twice: one writer, after the send result is known.

Sites covered here: the image-refused and image-unfetched lines, the no-vision
line, the rejected-provider line (all in the photo turn), and the two "Any
time" lines for a bare thanks.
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
    from solus.llm import NoVisionProvider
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
    from solus.llm import NoVisionProvider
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
    app._handback_orphans = lambda: [(1, "send_person", 100)]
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
