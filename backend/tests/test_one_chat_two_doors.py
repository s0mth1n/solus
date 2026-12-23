"""Row 125: one conversation, two doors, and the result goes where he is.

The row claims Telegram and WhatsApp share one session and one memory, and
that a worker result lands on the door he is on now. Both halves are real in
the tree - every inbound turn goes through app.handle into the one CHAT_SESSION
"chat", and the agent's tg object is a whatsapp.ChannelTG whose default_of asks
app._channel_now, which reads the door he last came through.

What was missing is a check that says so: with these, reverting either half
reds here.

The door in play is read at send time, not at turn start, because the result
of a worker started on one door can be ready after he has walked through the
other one.
"""
import asyncio

from test_core import make_app
from test_whatsapp import creds
from stick import whatsapp as W


class RecordingWA:
    """A WhatsApp channel that records instead of posting."""

    def __init__(self):
        self.said = []
        self.file_limit = 0

    async def send(self, text, reply_to=None, buttons=None):
        self.said.append(str(text))
        return len(self.said)


def _app(tmp_path):
    app, srv = make_app(tmp_path, {})
    return app, srv


def test_the_result_goes_to_the_door_he_last_came_through(tmp_path):
    app, srv = _app(tmp_path)
    try:
        wa = RecordingWA()
        tg_texts = []
        orig = app.tg.send

        async def send(t, *a, **k):
            tg_texts.append(str(t))
            return await orig(t, *a, **k)
        app.tg.send = send
        app.tg = W.ChannelTG(app.tg, wa, default="telegram",
                             default_of=app._channel_now)
        # he last came through WhatsApp, so that is the door in play
        app.store.kv_set("last_channel", "whatsapp")
        asyncio.run(app._say("Your report is ready."))
        assert wa.said == ["Your report is ready."], wa.said
        assert tg_texts == [], tg_texts
        # and when he walks back through Telegram, so does the next result
        app.store.kv_set("last_channel", "telegram")
        asyncio.run(app._say("The second one is ready."))
        assert tg_texts == ["The second one is ready."], tg_texts
        assert wa.said == ["Your report is ready."], wa.said
    finally:
        srv.stop()


def test_a_whatsapp_turn_is_answered_on_whatsapp(tmp_path):
    app, srv = _app(tmp_path)
    try:
        wa = RecordingWA()
        tg_texts = []
        orig = app.tg.send

        async def send(t, *a, **k):
            tg_texts.append(str(t))
            return await orig(t, *a, **k)
        app.tg.send = send
        app.tg = W.ChannelTG(app.tg, wa, default="telegram",
                             default_of=app._channel_now)
        token = W.CHANNEL.set("whatsapp")
        try:
            asyncio.run(app._say("Answered where you asked."))
        finally:
            W.CHANNEL.reset(token)
        assert wa.said == ["Answered where you asked."], wa.said
        assert tg_texts == [], tg_texts
    finally:
        srv.stop()


def test_both_doors_are_one_conversation(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "Noted."},
                                             {"content": "It is teal."}]})
    try:
        asyncio.run(app.handle({"text": "my favourite colour is teal",
                                "message_id": 1}))
        token = W.CHANNEL.set("whatsapp")
        try:
            asyncio.run(app.handle({"text": "what is my favourite colour?",
                                    "message_id": 2}))
        finally:
            W.CHANNEL.reset(token)
        sessions = {str(r["session"]) for r in app.store.db.execute(
            "SELECT session FROM messages").fetchall()}
        assert sessions == {"chat"}, sessions
        # one memory: the second turn was given the first turn's words
        prompts = [str(r["content"]) for r in app.store.db.execute(
            "SELECT content FROM messages WHERE role='user'").fetchall()]
        assert any("teal" in p for p in prompts), prompts
    finally:
        srv.stop()


def test_the_app_installs_the_door_wrapper_when_whatsapp_is_on(tmp_path,
                                                               monkeypatch):
    """The wiring line, not the wrapper.

    Solus.__init__ installs whatsapp.ChannelTG around its tg only when
    whatsapp_on is set, and passes default_of=self._channel_now. The three
    tests above build the wrapper themselves, so a revert of that line leaves
    them green - this one builds a real app with WhatsApp on and reads the
    object the product actually installed.
    """
    import os
    from test_core import MockLLMServer, make_cfg, FakeTG
    from stick.config import Provider
    from stick.store import Store
    from stick.llm import LLM
    from stick.agent import Stick

    srv = MockLLMServer({})
    provs = [Provider(name="p1", base_url=srv.url, api_key_env="K1",
                      model="m1")]
    os.environ["K1"] = "test"
    cfg = make_cfg(tmp_path, provs)
    cfg.whatsapp_on = True
    cfg.whatsapp_allowed = ["919000000001"]
    monkeypatch.setenv("SOLUS_WA_PHONE_NUMBER_ID", "1029384756")
    monkeypatch.setenv("SOLUS_WA_ACCESS_TOKEN", "EAAG-test-token")
    monkeypatch.setenv("SOLUS_WA_APP_SECRET", "app-secret-for-tests")
    app = Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())
    try:
        assert isinstance(app.tg, W.ChannelTG), type(app.tg)
        # the wrapper asks the product where he is, not a fixed default
        app.store.kv_set("last_channel", "whatsapp")
        assert app.tg.channel_now() == "whatsapp", app.tg.channel_now()
        bodies = []

        async def post(payload):
            bodies.append(payload.get("text", {}).get("body", ""))
            return {"messages": [{"id": "1"}]}
        monkeypatch.setattr(app.wa, "_post", post)
        app.wa.to = "919000000001"
        asyncio.run(app._say("The result, where you are."))
        assert bodies == ["The result, where you are."], bodies
        assert app.tg._real.sent == [], app.tg._real.sent
        # AND BACK THE OTHER WAY, which is what makes this a check on the
        # wiring rather than on a default: with the door set to Telegram the
        # same line must go to Telegram, so a wrapper that only ever uses its
        # default cannot pass both halves.
        app.store.kv_set("last_channel", "telegram")
        assert app.tg.channel_now() == "telegram", app.tg.channel_now()
        asyncio.run(app._say("The second result."))
        assert bodies == ["The result, where you are."], bodies
        assert [t for k, t in app.tg._real.sent if k == "text"] == \
            ["The second result."], app.tg._real.sent
    finally:
        srv.stop()
