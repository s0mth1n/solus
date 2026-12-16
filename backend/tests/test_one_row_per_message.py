"""One message he sends is one row in his history, however many retries.

Live on the box (main 12-16): one message produced four user rows in the
store - ids 51, 52, 53, 54, same text, at 15:26:39, 15:27:29, 15:28:35 and
15:29:55 - with twelve front_all_down_retry events in five minutes. The
rate-limited turn is parked and re-entered by the retry, and every re-entry
walked back through the same add_message call. So a throttled provider grew
his history a duplicate per retry, each indistinguishable from something he
typed, and anything that later counts or quotes his messages saw the same
words four times.

What is pinned: the row is written once, keyed on the inbound message id
rather than the text (two "ok"s are two things he said, one id is one
message), and the successful attempt after a retry does not add one either.
"""

import asyncio
from unittest.mock import AsyncMock

from test_core import make_app, run
from solus.llm import AllProvidersDown


def _user_rows(app):
    return [tuple(r) for r in app.store.db.execute(
        "SELECT id, content, msg_id FROM messages"
        " WHERE session='chat' AND role='user' ORDER BY id").fetchall()]


def _assistant_rows(app):
    return [tuple(r) for r in app.store.db.execute(
        "SELECT id, content FROM messages"
        " WHERE session='chat' AND role='assistant' ORDER BY id").fetchall()]


async def _drain(app, cap=20.0):
    """Let the parked retries finish: they are tasks of their own."""
    # get_running_loop, not get_event_loop: this runs inside a coroutine, and
    # the ambient getter is the one that raises once an earlier asyncio.run()
    # in the same process has cleared the policy's loop (main 12-16).
    end = asyncio.get_running_loop().time() + cap
    while app._queued and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.02)


def _app(tmp_path, script=None):
    app, srv = make_app(tmp_path, script or {"front": [{"content": "Goa it is."}],
                                             "memory": [{"content": "NOTHING"}]})
    app._queue_base_delay = 0.01
    app._say = AsyncMock()
    app._react_pick = lambda *a, **k: None
    return app, srv


def test_a_message_that_is_retried_forever_is_one_user_row(tmp_path):
    """A provider that always refuses: ten retries, one row."""
    app, srv = _app(tmp_path)
    calls = {"n": 0}

    async def refuses(*a, **k):
        calls["n"] += 1
        raise AllProvidersDown(45, provider="p1", model="m1",
                               reason="429 for 45s")

    app._chat = refuses
    app.llm.chat = refuses

    async def go():
        await app._front_turn("book the flight to goa", reply_to=101)
        await _drain(app)

    try:
        run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()
    assert calls["n"] >= 3, calls          # the retries really ran
    rows = _user_rows(app)
    assert len(rows) == 1, rows
    assert rows[0][1] == "book the flight to goa", rows
    assert rows[0][2] == 101, rows


def test_the_attempt_that_succeeds_does_not_add_a_second_row(tmp_path):
    """The first attempt parks; the retry answers. Still one row."""
    app, srv = _app(tmp_path)
    real = app._chat
    calls = {"n": 0}

    async def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AllProvidersDown(45, provider="p1", model="m1",
                                   reason="429 for 45s")
        return await real(*a, **k)

    app._chat = flaky

    async def go():
        await app._front_turn("book the flight to goa", reply_to=202)
        await _drain(app)

    try:
        run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()
    assert calls["n"] >= 2, calls          # parked once, then retried
    rows = _user_rows(app)
    assert len(rows) == 1, rows
    assert rows[0][2] == 202, rows
    assert _assistant_rows(app), "the retry never answered, so this proves nothing"


def test_two_messages_with_the_same_words_are_two_rows(tmp_path):
    """The dedupe is on the id, not the text: "ok" twice is two things he
    said, and a text match would swallow the second one."""
    app, srv = _app(tmp_path)
    try:
        run(asyncio.wait_for(app._front_turn("ok", reply_to=301), timeout=30))
        run(asyncio.wait_for(app._front_turn("ok", reply_to=302), timeout=30))
    finally:
        srv.stop()
    rows = [r for r in _user_rows(app) if r[1] == "ok"]
    assert len(rows) == 2, rows
    assert [r[2] for r in rows] == [301, 302], rows


def test_a_msg_id_that_is_not_an_id_is_said_not_swallowed(tmp_path):
    """The dedupe key is coerced once, and a key that cannot be coerced is
    logged rather than quietly switching the dedupe off."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        app.store.add_message("chat", "user", "one", msg_id="not-an-id")
        app.store.add_message("chat", "user", "two", msg_id=501)
        app.store.add_message("chat", "user", "two", msg_id=501)
    finally:
        srv.stop()
    rows = _user_rows(app)
    assert [r[1] for r in rows].count("one") == 1, rows
    assert [r[1] for r in rows].count("two") == 1, rows
    log = (tmp_path / "log.jsonl").read_text(encoding="utf-8")
    assert "message_msg_id_uncoercible" in log, log[-400:]


def test_a_dropped_turn_that_is_retried_is_still_one_row(tmp_path):
    """The resume path runs when the first attempt died, which is exactly when
    a duplicate would be most visible in his history.

    The first attempt wrote the row for message 401 before it broke, so the
    dropped-turn record carries that id. Saying "retry" re-runs the text
    through the front turn with the same id, and the row must not be written a
    second time.
    """
    import json

    app, srv = make_app(tmp_path, {"front": [{"content": "Goa it is."}],
                                   "memory": [{"content": "NOTHING"}]})
    app._say = AsyncMock()
    app._react_pick = lambda *a, **k: None
    app.store.add_message("chat", "user", "book the flight to goa", msg_id=401)
    app.store.kv_set("dropped_turn", json.dumps({
        "text": "book the flight to goa", "photo_id": None,
        "message_id": 401}))

    async def go():
        await app.handle({"text": "retry", "message_id": 402, "chat_id": 555})
        # the resume runs as its own task: let it finish inside the loop
        for _ in range(200):
            live = [t for t in list(app._handling) if not t.done()]
            if not live:
                break
            await asyncio.sleep(0.05)

    try:
        run(asyncio.wait_for(go(), timeout=40))
    finally:
        srv.stop()
    rows = [r for r in _user_rows(app) if r[1] == "book the flight to goa"]
    assert len(rows) == 1, rows
    assert rows[0][2] == 401, rows


def test_every_user_row_write_in_the_front_turn_passes_the_id():
    """The static half, because no driven test can reach all eight writes.

    Removing msg_id from the first of the eight user-row writes in
    _front_turn_inner leaves every other test green - the driven ones each
    exercise one path - so a regression at any single site would be invisible
    until it duplicated a row in his history. This walks the writes in that
    function and fails by name on any that does not pass reply_to.
    """
    import pathlib
    import re

    src = pathlib.Path("solus/agent.py").read_text(encoding="utf-8")
    start = src.index("async def _front_turn_inner")
    end = src.index("\n    async def ", start + 10)
    body = src[start:end]
    base_line = src[:start].count("\n") + 1
    writes = []
    for m in re.finditer(
            r'add_message\(CHAT_SESSION, "user",[^)]*\)', body, re.S):
        line = base_line + body[:m.start()].count("\n")
        writes.append((line, m.group(0)))
    assert writes, "no user-row writes found: the function moved"
    # THE FAILURE NAMES THE LINE, NOT ONLY THE COUNT (main 12-16): two stripped
    # writes produce two identical call texts, so a list of texts says how many
    # are wrong and not where they are.
    bad = ["line %d: %s" % (n, w.replace(chr(10), " ")[:80])
           for n, w in writes if "msg_id=reply_to" not in w]
    assert not bad, ("%d of %d user-row writes in _front_turn_inner do not "
                     "pass the message id:\n" % (len(bad), len(writes))
                     + "\n".join(bad))
