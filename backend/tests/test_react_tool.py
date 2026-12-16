"""The model can ask for a reaction, which it could not before.

The dispatcher handled a "react" event and the worker's tg emitted one, but
nothing in the tool surface produced it, so the handler was unreachable and
the row sat unmoved (12-17).
"""

import asyncio

from solus import tools as T


class _TG:
    def __init__(self):
        self.seen = []

    async def react(self, message_id, emoji=""):
        self.seen.append((message_id, emoji))


class _App:
    def __init__(self):
        self.tg = _TG()


def _ctx(tmp_path):
    from solus.store import Store
    return T.ToolContext(cfg=None, store=Store(str(tmp_path)))


def test_the_model_can_react_to_a_message(tmp_path):
    app = _App()
    out = asyncio.run(T.run_tool(
        "react", {"message_id": "42", "emoji": "\U0001f44d"}, _ctx(tmp_path),
        app=app))
    assert "reacted" in out, out
    assert app.tg.seen == [("42", "\U0001f44d")], app.tg.seen


def test_words_are_refused_rather_than_silently_dropped(tmp_path):
    app = _App()
    out = asyncio.run(T.run_tool(
        "react", {"message_id": "42", "emoji": "sounds good"}, _ctx(tmp_path),
        app=app))
    assert out.startswith("refused:"), out
    assert app.tg.seen == [], app.tg.seen


def test_an_empty_emoji_is_refused_because_it_removes_one(tmp_path):
    app = _App()
    out = asyncio.run(T.run_tool(
        "react", {"message_id": "42", "emoji": ""}, _ctx(tmp_path), app=app))
    assert out.startswith("error:"), out
    assert app.tg.seen == [], app.tg.seen


def test_a_missing_message_id_is_refused_and_says_which(tmp_path):
    app = _App()
    out = asyncio.run(T.run_tool(
        "react", {"emoji": "\U0001f44d"}, _ctx(tmp_path), app=app))
    assert "message_id" in out, out
    assert app.tg.seen == [], app.tg.seen
