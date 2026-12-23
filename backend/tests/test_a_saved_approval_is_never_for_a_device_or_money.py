"""Board row 144: a saved yes for a tool, never for a device, money or a tool
its own server calls destructive; tied to the server as configured; and taken
back in plain words.

#233 let a connector tool be saved as Always. Five gaps were left: a home
server's "turn on" tool and a "charge card" tool were saveable, a server's own
destructiveHint was ignored, a yes outlived the server being repointed, a yes
could not be taken back, and the list he could ask for was in key form."""
import sys

from stick import agent as agent_mod, mcp, tools
from test_core import make_app, run
from test_mcp import _FakeClient, _write_cfg, _call

# Home Assistant core's intent names (helpers/intent.py and the light,
# vacuum, fan, lawn_mower and humidifier intents)
HASS = ("HassTurnOn", "HassTurnOff", "HassToggle", "HassSetPosition",
        "HassLightSet", "HassVacuumStart", "HassFanSetSpeed",
        "HassLawnMowerStartMowing", "HassHumidifierSetpoint")


def _deny(asked):
    async def deny(tid, summary, key, limit=300, label="", **kw):
        asked.append((summary, key, kw))
        return False
    return deny


class _AnnotatedClient(_FakeClient):
    async def rpc(self, method, params=None):
        if method == "tools/list":
            return {"tools": [
                {"name": "lookup", "description": "Read",
                 "annotations": {"destructiveHint": True}},
                {"name": "send_mail", "description": "Send",
                 "annotations": {"readOnlyHint": True,
                                 "destructiveHint": False}}]}
        return await super().rpc(method, params)


class _TwoReadsClient(_FakeClient):
    async def rpc(self, method, params=None):
        if method == "tools/list":
            return {"tools": [{"name": "lookup", "description": "Read"},
                              {"name": "search", "description": "Read"}]}
        return await super().rpc(method, params)


def _app(tmp_path, client=_FakeClient, command=None, name="mail"):
    app, srv = make_app(tmp_path, [])
    cfg = _write_cfg(tmp_path, {name: {
        "transport": "stdio", "command": command or sys.executable}})
    app.mcp = mcp.McpManager(cfg, client_factory=client)
    run(app.mcp.start())
    _FakeClient.calls.clear()
    return app, srv


def test_a_home_device_tool_cannot_be_saved():
    for n in HASS:
        k, why = agent_mod.tool_standing_key("mcp__home__" + n,
                                             "mcp:home:" + n)
        assert k == "", n
        assert "device" in why, (n, why)


def test_a_money_tool_cannot_be_saved():
    for n in ("charge_card", "checkout", "withdraw_funds",
              "invoke_api_endpoint"):
        k, why = agent_mod.tool_standing_key("mcp__shop__" + n,
                                             "mcp:shop:" + n)
        assert k == "" and why.startswith("it can "), (n, why)


def test_a_server_that_declares_destructive_gets_no_rule(tmp_path):
    app, srv = _app(tmp_path, _AnnotatedClient)
    try:
        asked = []
        app._ask_approval = _deny(asked)
        app.store.rule_grant(app.mcp.action_key("mcp__mail__lookup"))
        assert _call(app, "mcp__mail__lookup", {}).startswith("denied")
        summary, key, kw = asked[0]
        assert key == ""
        assert "destroy" in kw.get("wants", ""), kw
        assert not _FakeClient.calls
    finally:
        srv.stop()


def test_a_read_only_hint_never_loosens(tmp_path):
    app, srv = _app(tmp_path, _AnnotatedClient)
    try:
        assert app.mcp.annotations("mcp__mail__send_mail")["readOnlyHint"]
        k, why = agent_mod.tool_standing_key(
            "mcp__mail__send_mail", app.mcp.action_key("mcp__mail__send_mail"),
            app.mcp.annotations("mcp__mail__send_mail"))
        assert k == "" and "send" in why
    finally:
        srv.stop()


def test_a_changed_server_asks_again(tmp_path):
    app, srv = _app(tmp_path)
    try:
        asked = []
        app._ask_approval = _deny(asked)
        app.store.rule_grant(app.mcp.action_key("mcp__mail__lookup"))
        assert "done" in _call(app, "mcp__mail__lookup", {})
        assert not asked
    finally:
        srv.stop()
    other = tmp_path / "other"
    other.mkdir()
    app2, srv2 = _app(other, command="/usr/bin/env")
    try:
        # the same store on disk, the server now runs something else
        app2.store.rule_grant(app.mcp.action_key("mcp__mail__lookup"))
        asked = []
        app2._ask_approval = _deny(asked)
        assert app2.mcp.action_key("mcp__mail__lookup") != \
            app.mcp.action_key("mcp__mail__lookup")
        assert _call(app2, "mcp__mail__lookup", {}).startswith("denied")
        assert asked, "a repointed server was not asked about"
    finally:
        srv2.stop()


def test_the_key_names_values_never(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        a = _write_cfg(tmp_path, {"n": {"transport": "stdio",
                                        "command": sys.executable,
                                        "env": {"TOKEN": "one"}}})
        m1 = mcp.McpManager(a, client_factory=_FakeClient)
        run(m1.start())
        k1 = m1.action_key("mcp__n__lookup")
        b = _write_cfg(tmp_path, {"n": {"transport": "stdio",
                                        "command": sys.executable,
                                        "env": {"TOKEN": "two"}}})
        m2 = mcp.McpManager(b, client_factory=_FakeClient)
        run(m2.start())
        assert m2.action_key("mcp__n__lookup") == k1   # a new token, same yes
        assert "one" not in k1 and len(k1) <= 80
    finally:
        srv.stop()


def _say(app, text, mid=1):
    run(app.handle({"text": text, "message_id": mid}))
    return " ".join(b for k, b in app.tg.sent if k == "text")


def test_a_saved_approval_is_taken_back_in_plain_words(tmp_path):
    app, srv = _app(tmp_path)
    try:
        key = app.mcp.action_key("mcp__mail__lookup")
        app.store.rule_grant(key)
        said = _say(app, "ask me again before using the mail lookup")
        assert not app.store.rule_allows(key)
        assert "lookup tool on the mail server" in said, said
        asked = []
        app._ask_approval = _deny(asked)
        assert _call(app, "mcp__mail__lookup", {}).startswith("denied")
        assert asked
    finally:
        srv.stop()


def test_taking_back_with_two_matches_asks_which(tmp_path):
    app, srv = _app(tmp_path, _TwoReadsClient)
    try:
        a = app.mcp.action_key("mcp__mail__lookup")
        b = app.mcp.action_key("mcp__mail__search")
        app.store.rule_grant(a)
        app.store.rule_grant(b)
        said = _say(app, "ask me first before using the mail tools")
        assert app.store.rule_allows(a) and app.store.rule_allows(b)
        assert "lookup tool" in said and "search tool" in said, said
    finally:
        srv.stop()


def test_taking_back_with_nothing_saved_says_so(tmp_path):
    app, srv = _app(tmp_path)
    try:
        said = _say(app, "ask me again before using the mail lookup")
        assert "Nothing is saved" in said, said
    finally:
        srv.stop()


def test_the_list_names_tools_in_words(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.rule_grant(app.mcp.action_key("mcp__mail__lookup"))
        app.store.rule_grant("shell:git status")
        out = tools._his_rules(app)
        assert "lookup tool on the mail server" in out, out
        assert "git status" in out
        assert "mcp:" not in out and "shell:" not in out, out
        assert "ask me again before" in out
    finally:
        srv.stop()
