"""What the photo and vision lane records when it sends, and when it cannot.

The batch of 18 photo and vision files (150 tests, all green on 12-17) had no
opinion about a refused send: none of them patches _say or fakes a transport
refusal. So the lane could write a row claiming a line went out and stay green,
which is exactly what _say_photo_doc did until ef7a3366 and what _say_photo and
_say_voice did until this branch: a picture reached him and left no record.

The map, so the next person does not have to re-derive it:

  site                              sends                    row of its own
  _say_photo_doc                    the one line of a        YES, written after
                                    photo-document turn      the send, only when
                                                             it landed
  _photo_wait_note                  "Still reading it."      none
  _relay_worker_event kind=photo    the worker's picture     none
  _say_photo                        transport wrapper        one sent_files row,
                                                             kind=photo, when
                                                             it landed
  _say_voice                        transport wrapper        one sent_files row,
                                                             kind=voice, when
                                                             it landed
  _send_document                    the built document       none (a refused
                                                             file says a line)

The first row used to be broken and is not any more: _say_photo_doc wrote the
user and assistant rows before `await self._say(...)`, so a refused
photo-document line left an assistant row claiming a line that never landed.
That landed as ef7a3366 (branch solus/card-ack-refused-gated-90496b4cf406,
2ab9d81e, carrying 90496b4c): the send comes first, the assistant row is written
only when _went_ok says the line went, and a refused line traces
photo_doc_unsaid instead. tests/test_card_ack_delivery.py holds its cases. The
user row is still written either way, because his message did arrive. The
pre-existing tests/test_ack_delivery.py is the schedule-ack file and holds no
photo case at all.

The funnel writes the row, not the call sites: _say -> _record_said records one
assistant row for every line that LANDS, and none for a line the transport
refuses. That is why a site with no row of its own is still covered: the record
must hold exactly one row for a delivered line and none for a refused one, and
a site that starts writing its own row reds these tests instead of quietly
doubling the record or claiming a refusal was delivered.

This file pins both columns: each site with no row of its own is
driven with a refused send AND with a delivered one, and the record must hold
none in the first case and exactly one, written by the funnel, in the second.
A site that grows a row of its own later reds here, which is the point - the
judgement that these write nothing should be a test, not my word.
"""

import asyncio

from test_core import make_app
import solus.agent as agent_mod


def _rows(app):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE session='chat' "
        "AND role='assistant'").fetchall()]


def _files(app, kind=None):
    q = "SELECT kind, name, path FROM sent_files"
    args = ()
    if kind:
        q += " WHERE kind=?"
        args = (kind,)
    return [dict(r) for r in app.store.db.execute(q, args).fetchall()]


def _turn(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 3,
                                   "worker": [{"content": "done"}]})
    return app, srv


def _wait_note(app, refuse):
    """Drive _photo_wait_note with its timer at zero and its task claim set."""
    async def go():
        app._photo_wait_task = asyncio.current_task()
        orig = app._say

        async def maybe_refusing(text, *a, **k):
            if refuse and str(text) == agent_mod.PHOTO_WAIT_LINE:
                return 0
            return await orig(text, *a, **k)

        app._say = maybe_refusing
        await app._photo_wait_note()
    asyncio.run(go())


def test_the_wait_note_writes_no_row_when_the_send_is_refused(tmp_path,
                                                              monkeypatch):
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0)
    app, srv = _turn(tmp_path)
    try:
        before = _rows(app)
        _wait_note(app, refuse=True)
        after = _rows(app)
    finally:
        srv.stop()
    assert after == before, (
        "the wait note left a row for a line that was refused: %r -> %r"
        % (before, after))


def test_the_wait_note_writes_no_row_when_it_lands(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "PHOTO_WAIT_NOTE", 0)
    app, srv = _turn(tmp_path)
    try:
        before = _rows(app)
        _wait_note(app, refuse=False)
        after = _rows(app)
        sent = [t for _c, t in app.tg.sent]
    finally:
        srv.stop()
    assert len(after) == len(before) + 1, (
        "a delivered line must leave exactly one row: %r -> %r"
        % (before, after))
    assert after[-1] == agent_mod.PHOTO_WAIT_LINE, after
    assert any(agent_mod.PHOTO_WAIT_LINE in t for t in sent), sent


def _relay(app, refuse):
    async def go():
        orig = app._say_photo

        async def maybe_refusing(path, caption="", **k):
            if refuse:
                return 0
            return await orig(path, caption=caption, **k)

        app._say_photo = maybe_refusing
        await app._relay_worker_event(
            1, {"kind": "photo", "path": "/tmp/pic.png",
                "caption": "sunset over the ghats", "reply_to": 5})
    asyncio.run(go())


def test_the_worker_photo_relay_writes_no_row_when_the_send_is_refused(
        tmp_path):
    app, srv = _turn(tmp_path)
    try:
        before = _rows(app)
        _relay(app, refuse=True)
        after = _rows(app)
    finally:
        srv.stop()
    assert after == before, (
        "the worker photo relay wrote a row for a refused picture: %r -> %r"
        % (before, after))


# ---- the row a delivered picture or voice note leaves -------------------
#
# sent_files is the durable record of what reached him (the files lane's row,
# 12-17) and it was written only for documents: _deliver_files records, and
# _say_photo/_say_voice called the transport directly. They record now, at the
# wrappers, only when the transport took it. The row is in sent_files and NOT
# in messages on purpose - a picture is not prose, so nothing that reads the
# conversation for what he was told should pick it up as a sentence.


def _photo(app, refuse=False):
    async def send_photo(path, caption="", reply_to=None):
        app.tg.sent.append(("photo", path))
        return False if refuse else True

    app.tg.send_photo = send_photo


def _voice(app, refuse=False):
    async def send_voice(audio, ext="ogg", caption="", reply_to=None):
        return False if refuse else True

    app.tg.send_voice = send_voice


def test_a_delivered_worker_photo_leaves_one_file_row_and_no_message_row(
        tmp_path):
    app, srv = _turn(tmp_path)
    try:
        before = _rows(app)
        _photo(app)
        asyncio.run(app._relay_worker_event(
            1, {"kind": "photo", "path": "/tmp/pic.png",
                "caption": "sunset over the ghats", "reply_to": 5}))
        files = _files(app, "photo")
        rows = _rows(app)
    finally:
        srv.stop()
    assert len(files) == 1, files
    assert files[0]["name"] == "sunset over the ghats", files
    assert files[0]["path"] == "/tmp/pic.png", files
    assert rows == before, (
        "a delivered picture was written into the conversation as prose: %r"
        % (rows,))


def test_a_refused_worker_photo_leaves_no_file_row(tmp_path):
    app, srv = _turn(tmp_path)
    try:
        _photo(app, refuse=True)
        asyncio.run(app._relay_worker_event(
            1, {"kind": "photo", "path": "/tmp/pic.png",
                "caption": "sunset over the ghats", "reply_to": 5}))
        files = _files(app, "photo")
        rows = _rows(app)
    finally:
        srv.stop()
    assert files == [], (
        "a refused picture left a row claiming it reached him: %r" % (files,))
    assert rows == [], rows


def test_a_delivered_voice_note_leaves_one_row_naming_it(tmp_path):
    app, srv = _turn(tmp_path)
    try:
        _voice(app)
        asyncio.run(app._say_voice(b"\x00audio", "ogg"))
        files = _files(app, "voice")
        rows = _rows(app)
    finally:
        srv.stop()
    assert len(files) == 1, files
    assert files[0]["name"] == "voice note.ogg", files
    assert rows == [], (
        "a voice note was written into the conversation as prose: %r" % (rows,))


def test_a_refused_voice_note_leaves_no_row(tmp_path):
    app, srv = _turn(tmp_path)
    try:
        _voice(app, refuse=True)
        asyncio.run(app._say_voice(b"\x00audio", "ogg"))
        files = _files(app, "voice")
    finally:
        srv.stop()
    assert files == [], files
