"""The model can ask for a reaction, which it could not before.

The dispatcher handled a "react" event and the worker's tg emitted one, but
nothing in the tool surface produced it, so the handler was unreachable and
the row sat unmoved (12-17).
"""

import asyncio

from stick import tools as T


class _TG:
    def __init__(self):
        self.seen = []

    async def react(self, message_id, emoji=""):
        self.seen.append((message_id, emoji))
        return True


class _App:
    def __init__(self):
        self.tg = _TG()


def _ctx(tmp_path):
    from stick.store import Store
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


def test_a_reaction_the_channel_refused_is_not_reported_as_done(tmp_path):
    """Telegram.react catches the API's error and prints it. The tool must
    follow the answer, not precede it: a stale id is not a done reaction."""
    class _Failing(_TG):
        async def react(self, message_id, emoji=""):
            self.seen.append((message_id, emoji))
            return False
    app = _App()
    app.tg = _Failing()
    out = asyncio.run(T.run_tool(
        "react", {"message_id": "999999", "emoji": "\U0001f44d"},
        _ctx(tmp_path), app=app))
    assert "reacted" not in out, out
    assert "could not react" in out, out


def test_a_zero_width_space_is_refused(tmp_path):
    app = _App()
    for bad in ("\u200b", "\u200d", "\ufeff"):
        out = asyncio.run(T.run_tool(
            "react", {"message_id": "42", "emoji": bad}, _ctx(tmp_path),
            app=app))
        assert out.startswith("refused:"), (bad, out)
    assert app.tg.seen == [], app.tg.seen


def test_a_worker_proxy_says_it_cannot_see_whether_it_landed(tmp_path):
    class _Proxy(_TG):
        async def react(self, message_id, emoji=""):
            self.seen.append((message_id, emoji))
            return None
    app = _App()
    app.tg = _Proxy()
    out = asyncio.run(T.run_tool(
        "react", {"message_id": "42", "emoji": "\U0001f44d"},
        _ctx(tmp_path), app=app))
    assert "cannot see whether it landed" in out, out
    assert not out.startswith("reacted"), out


def test_a_box_with_no_channel_says_nothing_was_sent(tmp_path):
    """NullTG is the no-channel box: it must not answer as though it asked."""
    from stick.telegram import NullTG
    app = _App()
    app.tg = NullTG()
    out = asyncio.run(T.run_tool(
        "react", {"message_id": "12345", "emoji": "\U0001f44d"},
        _ctx(tmp_path), app=app))
    assert "could not react" in out, out
    assert "asked the channel" not in out, out


def test_the_pick_skips_a_reaction_already_used():
    """The table is the vocabulary and pick chooses within it.

    Row 4's claim, measured: every emoji the picker returns is in TABLE, the
    first choice is the group's first member, and a member already in the
    recent window is skipped so the same emoji does not land several turns in
    a row. The one test that named pick passed an empty window, so it stayed
    green whatever pick did with the window it was given.
    """
    from stick import reacts
    group = ["👀", "✍️", "🤔"]
    assert all(e in reacts.TABLE for e in group)
    assert reacts.pick(group, []) == "👀"
    assert reacts.pick(group, ["👀"]) == "✍️"
    assert reacts.pick(group, ["👀", "✍️"]) == "🤔"
    assert reacts.pick(group, list(group)) == "👀"      # window covers it all
    assert reacts.pick(reacts.SEEN, []) in reacts.TABLE
