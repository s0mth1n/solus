"""The bot's profile line says Online while it runs, Offline when it stops.

Find 37 of docs/COMPARISON.md. Ported shape, read at hermes-agent f19ebcf:
apps/docs/content/en/user-guide/messaging/telegram.md, "Online/Offline status
indicator" - the Bot API has no presence dot for bots, so the closest surface is
the bot's short description; set Online at connect and Offline on a clean
shutdown, off by default because it mutates the bot's global profile, the
owner's own text read and saved BEFORE the first Online, and no status written
at all in a run where that read fails.

What is pinned here is the wiring and the two rules that make it safe: with the
flag off nothing is written, and the owner's text is saved before anything
replaces it.
"""
import asyncio

from stick import telegram
from stick.agent import Stick
from test_core import make_app


class Bot:
    """A Telegram stand-in that records what was asked of it."""

    def __init__(self, desc="the owner's own line", fail_read=False):
        self.calls = []
        self.desc = desc
        self.fail_read = fail_read

    async def __call__(self, method, **kwargs):
        self.calls.append((method, kwargs.get("json") or {}))
        if method == "getMyShortDescription":
            if self.fail_read:
                raise RuntimeError("no answer")
            return {"short_description": self.desc}
        if method == "getMe":
            return {"username": "stick_bot"}
        return True


def _tg(store, on):
    tg = telegram.Telegram("123:abc", [7], store=store)
    tg.status_indicator = on
    return tg


def test_with_the_flag_off_nothing_is_written(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    bot = Bot()
    tg = _tg(app.store, False)
    tg._post = bot
    asyncio.run(tg.status_connect())
    assert bot.calls == [], bot.calls
    srv.stop()


def test_his_text_is_saved_before_online_replaces_it(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    bot = Bot()
    tg = _tg(app.store, True)
    tg._post = bot
    asyncio.run(tg.status_connect())
    names = [m for m, _ in bot.calls]
    assert names == ["getMyShortDescription", "setMyShortDescription"], names
    assert bot.calls[-1][1] == {"short_description": "Online"}, bot.calls
    assert app.store.kv_get(telegram.Telegram.STATUS_KEY) == \
        "the owner's own line"
    srv.stop()


def test_a_read_that_fails_writes_no_status(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    bot = Bot(fail_read=True)
    tg = _tg(app.store, True)
    tg._post = bot
    asyncio.run(tg.status_connect())
    assert [m for m, _ in bot.calls] == ["getMyShortDescription"], bot.calls
    srv.stop()


def test_turning_the_flag_off_puts_his_text_back(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.store.kv_set(telegram.Telegram.STATUS_KEY, "the owner's own line")
    bot = Bot()
    tg = _tg(app.store, False)
    tg._post = bot
    asyncio.run(tg.status_connect())
    assert bot.calls == [("setMyShortDescription",
                          {"short_description": "the owner's own line"})], \
        bot.calls
    assert app.store.kv_get(telegram.Telegram.STATUS_KEY) == ""
    srv.stop()


def test_offline_is_written_on_a_clean_stop_only_when_enabled(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    on, off = Bot(), Bot()
    _tg(app.store, True)._post = on
    tg_on = _tg(app.store, True)
    tg_on._post = on
    asyncio.run(tg_on.status_offline())
    assert on.calls == [("setMyShortDescription",
                         {"short_description": "Offline"})], on.calls
    tg_off = _tg(app.store, False)
    tg_off._post = off
    asyncio.run(tg_off.status_offline())
    assert off.calls == [], off.calls
    srv.stop()


def test_a_clean_shutdown_asks_the_bot_for_offline(tmp_path):
    """The edge: the stop path calls it, not just the method existing.

    The harness's transport is a stand-in without the method, so the edge is
    recorded on the object the stop path actually reaches for.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    asked = []

    async def _offline():
        asked.append(1)

    app.tg.status_offline = _offline
    asyncio.run(app.shutdown())
    assert asked == [1], asked
    srv.stop()


def test_a_transport_without_the_method_is_a_no_op(tmp_path):
    """The stand-in transport has no status line: the stop must not care."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    assert not hasattr(app.tg, "status_offline")
    asyncio.run(app.shutdown())          # would raise if it were not guarded
    srv.stop()
