"""Row 126: the opt-in Telegram userbot, sending from his own account.

Off by default; with it on, every send is a card first, a group the bot is
not in and a person he never wrote to are refused by name, the first flood
wait stops the send without a retry, and one file turns it off with no
restart. No MTProto library is used: a fake client stands in for the user
session, and nothing here touches the network.
"""
import asyncio
import os

import pytest
import yaml

from solus import userbot
from solus.agent import Solus
from solus.config import Config, Provider, load
from solus.llm import LLM
from solus.store import Store
from test_core import APPS, FakeTG, make_cfg, make_unimportable, run


class FakeClient:
    """Stands in for the user session: records every call it gets."""

    def __init__(self, spoke=(), flood=None):
        self.spoke = set(spoke)
        self.sent = []
        self.calls = 0
        self.flood = flood          # an exception to raise on the next send

    async def send_message(self, chat_id, text):
        self.calls += 1
        if self.flood is not None:
            exc, self.flood = self.flood, None
            raise exc
        self.sent.append((chat_id, text))
        return 1000 + len(self.sent)

    async def spoke_to(self, user_id):
        return user_id in self.spoke

    async def close(self):
        pass


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _bot(tmp_path, client, granted=True, chats=(), clock=None):
    asked = []

    async def ask(chat_id, text):
        asked.append((chat_id, text))
        return granted

    ub = userbot.UserBot(client, str(tmp_path), ask=ask,
                         bot_chats=lambda: list(chats),
                         clock=clock or Clock())
    return ub, asked


def _provs():
    return [Provider(name="p1", base_url="http://127.0.0.1:1/v1",
                     api_key_env="K1", model="m1")]


def _app(tmp_path, **kw):
    cfg = make_cfg(tmp_path, _provs(), **kw)
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    APPS.append(app)
    return app


@pytest.fixture
def factory(monkeypatch):
    """Install a counting client factory and take it out afterwards."""
    made = []

    def make(session):
        made.append(session)
        return FakeClient()
    monkeypatch.setattr(userbot, "_FACTORY", make)
    return made


def test_with_no_session_nothing_loads_and_no_client_is_built(tmp_path,
                                                              factory,
                                                              monkeypatch):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    raw = yaml.safe_load(open(os.path.join(here, "config.example.yaml")))
    assert raw["userbot"]["enabled"] is False
    assert not raw["userbot"]["session"]
    cfg = make_cfg(tmp_path, _provs())
    assert cfg.userbot_on is False and cfg.userbot_session_path == ""
    # the default agent: no userbot, and the factory is never asked
    app = _app(tmp_path / "a")
    assert app.userbot is None
    # on, but with no session path: still nothing built
    app = _app(tmp_path / "b", userbot_on=True)
    assert app.userbot is None
    assert factory == []

    class _App:
        cfg = make_cfg(tmp_path, _provs(), userbot_on=True)
        store = None
    assert userbot.register(_App()) is None
    # a session path with the flag off: still nothing built
    _App.cfg = make_cfg(tmp_path, _provs(), userbot_session="u.session")
    assert userbot.register(_App()) is None
    assert factory == []
    # and the agent never even imports the module unless the flag and the
    # session are both set: with it unimportable, a flag-off agent builds
    # and nothing tried to load it
    make_unimportable(monkeypatch, "solus.userbot")
    events = []
    real = Solus.trace

    def rec(self, event, **kw):
        events.append(event)
        return real(self, event, **kw)
    monkeypatch.setattr(Solus, "trace", rec)
    for sub, kw in (("c", {}), ("d", {"userbot_session": "u.session"}),
                    ("e", {"userbot_on": True})):
        app = _app(tmp_path / sub, **kw)
        assert app.userbot is None
    assert "userbot_register_error" not in events


def test_on_with_a_session_builds_one_client_on_its_own_file(tmp_path,
                                                             factory):
    app = _app(tmp_path, userbot_on=True, userbot_session="userbot.session")
    assert isinstance(app.userbot, userbot.UserBot)
    want = os.path.realpath(os.path.join(str(tmp_path), "userbot.session"))
    assert factory == [want]
    assert want != os.path.realpath(os.path.join(str(tmp_path),
                                                 "telegram_token"))


def test_the_session_is_never_the_bot_token_file(tmp_path, monkeypatch):
    for bad in ("telegram_token", "telegram.json", "../elsewhere", "."):
        cfg = make_cfg(tmp_path, _provs(), userbot_on=True,
                       userbot_session=bad)
        assert cfg.userbot_session_path == ""
        with pytest.raises(ValueError, match="userbot.session"):
            cfg.validate()
    tok = tmp_path / "bot.tok"
    monkeypatch.setenv("SOLUS_TG_TOKEN_FILE", str(tok))
    cfg = make_cfg(tmp_path, _provs(), userbot_on=True,
                   userbot_session="bot.tok")
    with pytest.raises(ValueError, match="bot token"):
        cfg.validate()
    # its own config block, read from the file
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump({
        "telegram": {"allowed_users": [1]},
        "providers": [{"name": "p1", "base_url": "http://127.0.0.1:1/v1",
                       "api_key_env": "K1", "model": "m1"}],
        "paths": {"data": str(tmp_path)},
        "userbot": {"enabled": True, "session": "me.session"}}))
    monkeypatch.delenv("SOLUS_TG_TOKEN_FILE")
    c = load(str(p))
    assert c.userbot_on is True
    assert c.userbot_session_path == os.path.realpath(
        str(tmp_path / "me.session"))


def test_a_send_shows_a_card_and_sends_nothing_until_approved(tmp_path):
    client = FakeClient(spoke={42})
    answer = {}
    asked = []

    async def ask(chat_id, text):
        asked.append((chat_id, text))
        await answer["gate"].wait()
        return answer["yes"]

    ub = userbot.UserBot(client, str(tmp_path), ask=ask,
                         bot_chats=lambda: [])

    async def go(yes):
        answer["yes"] = yes
        gate = answer["gate"] = asyncio.Event()   # one per event loop
        t = asyncio.ensure_future(ub.send(42, "see you at 3"))
        for _ in range(5):
            await asyncio.sleep(0)
        # the card is up and nothing has gone
        assert asked[-1] == (42, "see you at 3")
        assert client.sent == [] and client.calls == 0
        gate.set()
        return await t

    res = run(go(False))
    assert res["ok"] is False and res["reason"] == "denied"
    assert client.calls == 0
    res = run(go(True))
    assert res["ok"] is True
    assert client.sent == [(42, "see you at 3")]


def test_the_card_goes_through_the_agents_approval_path(tmp_path):
    seen = []

    class _App:
        cfg = make_cfg(tmp_path, _provs(), userbot_on=True,
                       userbot_session="u.session")
        store = None

        def _new_request_id(self):
            return 7

        async def _ask_approval(self, task_id, command, action_key, **kw):
            seen.append((task_id, command, kw))
            return False

    client = FakeClient(spoke={42})
    ub = userbot.register(_App(), factory=lambda s: client)
    res = run(ub.send(42, "hello"))
    assert res["reason"] == "denied" and client.calls == 0
    (tid, words, kw), = seen
    assert tid == 7 and words == "hello"
    assert kw["kind"] == "send" and kw["target"] == "42"
    assert "target" in kw["needs"]


def test_a_send_to_a_chat_the_bot_is_not_in_is_refused_by_name(tmp_path):
    client = FakeClient()
    ub, asked = _bot(tmp_path, client, chats=[-100111])
    res = run(ub.send(-100222, "hi all"))
    assert res["ok"] is False and res["reason"] == "bot_not_in_chat"
    assert "-100222" in res["said"]
    assert asked == [] and client.calls == 0
    # the group the bot IS in goes, after the card
    res = run(ub.send(-100111, "hi all"))
    assert res["ok"] is True and asked == [(-100111, "hi all")]


def test_a_dm_to_someone_he_never_wrote_to_is_refused(tmp_path):
    client = FakeClient(spoke={5})
    ub, asked = _bot(tmp_path, client)
    res = run(ub.send(9, "hey"))
    assert res["ok"] is False and res["reason"] == "never_spoke"
    assert "9" in res["said"]
    assert asked == [] and client.calls == 0
    assert run(ub.send(5, "hey"))["ok"] is True


def test_a_flood_wait_stops_the_send_and_is_reported_not_retried(tmp_path):
    clock = Clock()
    client = FakeClient(spoke={42}, flood=userbot.FloodWait(30))
    ub, asked = _bot(tmp_path, client, clock=clock)
    res = run(ub.send(42, "one"))
    assert res["ok"] is False and res["reason"] == "flood_wait"
    assert res["wait_s"] == 30
    assert "30" in res["said"]
    assert client.calls == 1 and client.sent == []
    # held: the next send is refused without a card or a call
    res = run(ub.send(42, "two"))
    assert res["reason"] == "flood_wait"
    assert client.calls == 1 and len(asked) == 1
    # once the account's own wait has passed it goes again
    clock.now += 31
    assert run(ub.send(42, "three"))["ok"] is True
    assert client.calls == 2

    class FloodWaitError(Exception):      # a library's own shape
        def __init__(self, seconds):
            self.seconds = seconds
    client.flood = FloodWaitError(12)
    res = run(ub.send(42, "four"))
    assert res["reason"] == "flood_wait" and res["wait_s"] == 12
    assert client.calls == 3


def test_one_file_switches_it_off_without_a_restart(tmp_path):
    client = FakeClient(spoke={42})
    ub, asked = _bot(tmp_path, client)
    assert run(ub.send(42, "a"))["ok"] is True
    open(os.path.join(str(tmp_path), "userbot.off"), "w").close()
    res = run(ub.send(42, "b"))
    assert res["ok"] is False and res["reason"] == "disabled"
    assert client.calls == 1 and len(asked) == 1
    userbot.enable(str(tmp_path))
    assert run(ub.send(42, "c"))["ok"] is True
    # switched off while the card was waiting: the tap does not send

    async def ask_then_off(chat_id, text):
        userbot.disable(str(tmp_path))
        return True
    ub._ask = ask_then_off
    res = run(ub.send(42, "d"))
    assert res["reason"] == "disabled"
    assert client.sent == [(42, "a"), (42, "c")]


def test_the_session_check_cannot_be_walked_around(tmp_path, monkeypatch):
    """Links and odd names do not get the userbot onto the bot's files or
    the store: a symlink resolves to its target, a hard link is the same
    file, and anything that is not a *.session file is refused."""
    monkeypatch.delenv("SOLUS_TG_TOKEN_FILE", raising=False)
    tok = tmp_path / "telegram_token"
    tok.write_text("123:abc")
    (tmp_path / "solus.db").write_text("")
    os.symlink(str(tok), str(tmp_path / "soft.session"))
    os.link(str(tok), str(tmp_path / "hard.session"))
    os.link(str(tmp_path / "solus.db"), str(tmp_path / "store.session"))
    for bad in ("soft.session", "hard.session", "store.session",
                "solus.db", "notes.txt", "sub/../../x.session",
                str(tmp_path.parent / "x.session")):
        cfg = make_cfg(tmp_path, _provs(), userbot_on=True,
                       userbot_session=bad)
        assert cfg.userbot_session_path == "", bad
        with pytest.raises(ValueError, match="userbot.session"):
            cfg.validate()
    ok = make_cfg(tmp_path, _provs(), userbot_on=True,
                  userbot_session="sub/me.session")
    assert ok.userbot_session_path == os.path.realpath(
        str(tmp_path / "sub" / "me.session"))


def test_a_card_that_cannot_be_shown_sends_nothing_and_does_not_raise(
        tmp_path):
    client = FakeClient(spoke={42})

    async def broken(chat_id, text):
        raise RuntimeError("card too long")
    ub = userbot.UserBot(client, str(tmp_path), ask=broken,
                         bot_chats=lambda: [])
    res = run(ub.send(42, "x" * 5000))
    assert res["ok"] is False and res["reason"] == "card_failed"
    assert client.calls == 0
    # a chat id that is not one is refused, not raised, and shows no card
    ub2, asked = _bot(tmp_path, client)
    res = run(ub2.send("@someone", "hi"))
    assert res["ok"] is False and res["reason"] == "bad_chat"
    assert asked == [] and client.calls == 0


def test_an_unreadable_off_switch_counts_as_off(tmp_path, monkeypatch):
    client = FakeClient(spoke={42})
    ub, asked = _bot(tmp_path, client)
    real = os.stat
    off = userbot.switch_path(str(tmp_path))

    def stat(path, *a, **kw):
        if os.fspath(path) == off:
            raise PermissionError(13, "denied", path)
        return real(path, *a, **kw)
    monkeypatch.setattr(os, "stat", stat)
    res = run(ub.send(42, "a"))
    assert res["ok"] is False and res["reason"] == "disabled"
    assert asked == [] and client.calls == 0
