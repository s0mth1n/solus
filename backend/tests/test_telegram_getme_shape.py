"""A getMe body that is not a bot object must not crash the boot path.

Found 12-17 on a stand-in Bot API: getMe answered {"ok": true, "result": true}
and setup() died on me.get("username") with an AttributeError from inside the
boot path, naming neither the token nor what arrived. A proxy, a captive portal
or an API change return the same shape.
"""
import asyncio

from solus.telegram import Telegram


def _run_setup(monkeypatch, payload):
    tg = Telegram("111:test", [424242])
    calls = []

    async def fake_post(method, **kw):
        calls.append(method)
        if method == "getMe":
            return payload
        return True

    monkeypatch.setattr(tg, "_post", fake_post)
    monkeypatch.setattr(tg, "_flush_outbox", lambda: asyncio.sleep(0))
    asyncio.run(tg.setup())
    return tg, calls


def test_getme_true_does_not_crash_the_boot_path(monkeypatch, capsys):
    tg, calls = _run_setup(monkeypatch, True)
    out = capsys.readouterr().out
    assert tg.bot_username == ""
    assert "not a bot object" in out, out
    assert "bool" in out, out


def test_getme_without_a_username_is_reported_not_guessed(monkeypatch, capsys):
    tg, _ = _run_setup(monkeypatch, {"id": 1, "is_bot": True})
    out = capsys.readouterr().out
    assert tg.bot_username == ""
    assert "not a bot object" in out, out


def test_a_real_bot_object_still_sets_the_username(monkeypatch):
    tg, calls = _run_setup(monkeypatch, {"id": 1, "is_bot": True,
                                         "username": "probe_bot"})
    assert tg.bot_username == "probe_bot"
    assert "setMyCommands" in calls
