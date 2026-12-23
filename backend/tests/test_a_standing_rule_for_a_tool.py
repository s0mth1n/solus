"""#233 / row 144: a connector or MCP tool can be saved as "always", and a
tool that sends, pays, deletes or acts on a device never can.

The card used to be asked every time, with no Always button, because "the
next call may carry different arguments". The rule is keyed by the tool, so
this file proves the three things the old gate could not: a granted rule
skips the card for the same tool and only that tool; a send tool refuses the
rule and its card says why; and saying it in plain words writes the same
rule the button would.
"""

import json

from stick import agent as agent_mod, mcp, tools
from test_core import make_app, run
from test_mcp import _call, _gate_app


def _deny(asked):
    async def deny(tid, summary, key, limit=300, label="", **kw):
        asked.append((summary, key, kw))
        return False
    return deny


# ---- the rule the card offers --------------------------------------------

def test_the_card_offers_a_rule_keyed_by_the_tool(tmp_path):
    app, srv = _gate_app(tmp_path)
    asked = []
    app._ask_approval = _deny(asked)
    assert _call(app, "mcp__mail__lookup", {}).startswith("denied")
    # the Always button's key
    assert asked[0][1] == app.mcp.action_key("mcp__mail__lookup")
    srv.stop()


def test_a_granted_rule_skips_the_card_for_that_tool_only(tmp_path):
    app, srv = _gate_app(tmp_path)
    asked = []
    app._ask_approval = _deny(asked)
    app.store.rule_grant(app.mcp.action_key("mcp__mail__lookup"))
    assert "done" in _call(app, "mcp__mail__lookup", {})
    assert not asked                            # the rule answered it
    # the same server, a different tool: still asked
    assert _call(app, "mcp__mail__send_mail", {}).startswith("denied")
    assert len(asked) == 1
    srv.stop()


# ---- the tools a rule may never cover ------------------------------------

def test_a_send_tool_refuses_the_rule_and_says_why(tmp_path):
    app, srv = _gate_app(tmp_path)
    asked = []
    app._ask_approval = _deny(asked)
    # written by hand, still no
    app.store.rule_grant(app.mcp.action_key("mcp__mail__send_mail"))
    assert _call(app, "mcp__mail__send_mail", {}).startswith("denied")
    summary, key, kw = asked[0]
    assert key == ""                            # no Always button
    assert "cannot cover" in kw.get("wants", "")
    assert kw.get("no_remember")
    srv.stop()


def test_tool_standing_key_refuses_every_acting_tool():
    for name in ("mcp__mail__send_message", "mcp__bank__pay_invoice",
                 "mcp__drive__delete_file", "mcp__notes__post_update",
                 "mcp__shop__place_order", "mcp__phone__tap",
                 "mcp__files__upload", "phone_call"):
        k, why = agent_mod.tool_standing_key(name, "mcp:x:y")
        assert k == "" and why, name
    k, why = agent_mod.tool_standing_key("mcp__files__echo", "mcp:files:echo")
    assert (k, why) == ("mcp:files:echo", "")


# ---- plain words ----------------------------------------------------------

def test_a_camel_case_name_is_refused_too():
    """The guard has to read the name the way the server spells it (#233
    review): the first cut matched snake and kebab only, so every one of these
    walked past the rule that exists for exactly them."""
    for name in ("mcp__slack__sendMessage", "mcp__gmail__sendEmail",
                 "mcp__x__deleteMessage", "mcp__x__executeShell",
                 "mcp__drive__uploadFile", "mcp__bank__payInvoice",
                 "chat_postMessage", "deleteFile"):
        k, why = agent_mod.tool_standing_key(name, "mcp:x:y")
        assert k == "" and why, name
    # and a read tool in the same spelling is still savable
    k, why = agent_mod.tool_standing_key("mcp__slack__readMessages",
                                         "mcp:slack:readMessages")
    assert (k, why) == ("mcp:slack:readMessages", "")


def _say(app, text):
    sent = []

    async def rec(out, **kw):
        sent.append(out)
    app._send_and_record = rec
    handled = run(app._plain_command_inner(text, {}))
    return handled, sent


def test_plain_words_write_the_same_rule_the_button_would(tmp_path):
    """The phrase is read while the card is still open, so the key is live.
    The card itself is tested above; what is under test here is the words."""
    app, srv = _gate_app(tmp_path)
    key = app.mcp.action_key("mcp__mail__lookup")   # the key the card set
    app._standing_key = key
    app._standing_key_why = ""
    handled, sent = _say(app, "you can always run that one without asking")
    assert handled and sent and "won't ask" in sent[0]
    assert app.store.rule_allows(key)
    asked = []
    app._ask_approval = _deny(asked)
    assert "done" in _call(app, "mcp__mail__lookup", {})
    assert not asked                             # and it really is skipped
    srv.stop()


def test_plain_words_cannot_save_a_send_tool(tmp_path):
    app, srv = _gate_app(tmp_path)
    app._standing_key = ""
    app._standing_key_why = "it can send"
    handled, sent = _say(app, "always send it without asking me")
    assert handled and sent and "can't stop asking" in sent[0]
    assert not app.store.rule_allows("mcp:mail:send_mail")
    srv.stop()


def test_a_later_standing_phrase_cannot_inherit_an_earlier_tool(tmp_path):
    """The remembered key is spent when the card is answered (#233 review):
    "you can always do that without asking" said later must not write a rule
    for whichever risky tool happened to be carded before it."""
    app, srv = _gate_app(tmp_path)

    async def allow(tid, summary, key, **kw):
        return True
    app._ask_approval = allow
    assert "done" in _call(app, "mcp__mail__lookup", {})
    assert getattr(app, "_standing_key", "") == ""
    handled, sent = _say(app, "you can always run that one without asking")
    assert not handled and not sent          # nothing to grant, nothing said
    assert not app.store.rule_allows("mcp:mail:lookup")
    srv.stop()
