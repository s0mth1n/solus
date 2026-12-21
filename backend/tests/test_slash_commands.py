"""Row 8: the compress handler says what it did, and refuses in words.

Only a worker loop compacted itself, so the front conversation grew until a
provider refused it, and the only cure was /new, which threw away what could
have been summarised (12-16).

F of the no-commands plan (12-21) took /compress off the chat path: a long
chat is compacted automatically now (part D), and nothing in plain words asks
for one on demand. What these four pin is the handler's own answers - the
numbers it says and the three refusals that leave the chat untouched - so
they call the kept handler directly, which the plan allows for a test whose
subject is the handler's own answer.
"""

import asyncio

import pytest

from solus import compact
from solus.agent import CHAT_SESSION
from test_core import make_app, run

SUMMARY = (
    "## Goal\nplan the pune weekend trip\n"
    "## Done\nshortlisted three places to stay\n"
    "## Facts\nPune, two friends, Saturday to Sunday\n"
    "## Pending\npick one and book it\n"
    "## Unverified\nNone.\n")


def _fill(app, n=30, words=200):
    for i in range(n):
        app.store.add_message(CHAT_SESSION, "user" if i % 2 == 0 else
                              "assistant", f"line {i} " + "word " * words)


def _replies(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _untouched(app, before, said):
    """The chat's own content is exactly what it was, and no compression ran.

    IT DOES NOT PIN THE ROW COUNT (12-16). Since f7c29335 ("Every user-facing
    send leaves a row") the refusal itself is stored: it is a line he was
    shown, and nothing could otherwise answer what he was told. These three
    tests went red on that count alone, which pinned the length of the send
    path rather than the thing their names promise. What is asserted here is
    the promise: every message that was in the chat is still there, in order;
    nothing was summarised, dropped or archived; and the only row a failed
    /compress may add is the sentence it sent him.
    """
    after = [r["content"] for r in app.store.history(CHAT_SESSION, 400)]
    assert after[:len(before)] == before, "the chat's own messages changed"
    extra = after[len(before):]
    assert len(extra) <= 1, extra
    if extra:
        assert extra[0] in said, (extra, said)
    arch = app.store.db.execute(
        "SELECT COUNT(*) FROM history_archive").fetchone()[0]
    assert arch == 0, arch


def test_a_short_chat_is_left_alone_and_says_so(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        monkeypatch.setattr(type(app), "_context_window", lambda self: 4000)
        app.store.add_message(CHAT_SESSION, "user", "hi")
        app.store.add_message(CHAT_SESSION, "assistant", "hello")
        run(app._command("/compress", {"message_id": 1}))
        said = _replies(app)
        assert any("Nothing worth compressing yet" in t for t in said), said
        # and nothing was touched
        _untouched(app, ["hi", "hello"], said)
    finally:
        srv.stop()


def test_a_long_chat_is_compressed_and_the_numbers_are_said(tmp_path,
                                                            monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        _fill(app)
        monkeypatch.setattr(type(app), "_context_window", lambda self: 4000)

        async def _summary(self, prompt):
            return SUMMARY

        monkeypatch.setattr(type(app), "_summarize_light", _summary)
        before_rows = app.store.history(CHAT_SESSION, 400)
        before = len(before_rows)
        assert before == 30
        before_tokens = compact.est_tokens(
            [{"role": r["role"], "content": r["content"]}
             for r in before_rows])
        run(app._command("/compress", {"message_id": 1}))
        said = _replies(app)
        line = [t for t in said if t.startswith("Compressed:")]
        assert line, said
        assert f"{before} messages down to" in line[0], line[0]
        after = app.store.history(CHAT_SESSION, 400)
        assert len(after) < before, (before, len(after))
        # the summary is in the chat, with the facts it must keep
        joined = " ".join(r["content"] for r in after)
        assert "## Facts" in joined and "Pune" in joined
        after_tokens = compact.est_tokens(
            [{"role": r["role"], "content": r["content"]} for r in after])
        assert after_tokens < before_tokens, (before_tokens, after_tokens)
        # and no message he wrote was lost: the originals are archived
        arch = app.store.db.execute(
            "SELECT COUNT(*) FROM history_archive").fetchone()[0]
        assert arch >= before, arch
    finally:
        srv.stop()


def test_a_summary_that_does_not_come_back_leaves_the_chat_alone(tmp_path,
                                                                 monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        _fill(app)
        monkeypatch.setattr(type(app), "_context_window", lambda self: 4000)

        async def _bad(self, prompt):
            return "too short"

        monkeypatch.setattr(type(app), "_summarize_light", _bad)
        before = [r["content"]
                  for r in app.store.history(CHAT_SESSION, 400)]
        assert len(before) == 30
        run(app._command("/compress", {"message_id": 1}))
        said = _replies(app)
        assert any("could not compress it" in t for t in said), said
        _untouched(app, before, said)
    finally:
        srv.stop()


def test_an_unknown_context_window_is_not_guessed_at(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        _fill(app)
        monkeypatch.setattr(type(app), "_context_window", lambda self: 0)
        before = [r["content"]
                  for r in app.store.history(CHAT_SESSION, 400)]
        assert len(before) == 30
        run(app._command("/compress", {"message_id": 1}))
        said = _replies(app)
        assert any("don't know how big the context is" in t for t in said), said
        _untouched(app, before, said)
    finally:
        srv.stop()
