"""Standing approvals: what a card can remember, and what it says when it
cannot.

/rules exists, the store holds rules and the resolver reads them, but in the
default smart mode every command that still cards is network, protected,
always-ask or consent tier, and none of those may be remembered (main 12-16:
any injected line can start with curl, so a standing rule would let the next
one through without a card). So the card says, before he answers, that it
asks every time and why - and a typed "always" says the rule was not
recorded instead of "Approved.".

One policy decides both: agent.remember_reason. These tests pin the policy,
the card, the typed answer, the app answer and the /rules line.
"""
import asyncio

import pytest

from stick import agent as ag
from test_core import make_app


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


async def _wait_card(app, needle, tries=400):
    for _ in range(tries):
        if any(needle in b for k, b in app.tg.sent if k == "text"):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"no card with {needle!r}: {app.tg.sent}")


def _tool_results(srv):
    """Every tool result the model was handed, in order (F, 12-21)."""
    out = []
    for body in srv.requests:
        for m in (body.get("messages") or []):
            if (m or {}).get("role") == "tool":
                out.append(str(m.get("content") or ""))
    return out


def _texts(app):
    return " ".join(b for k, b in app.tg.sent if k == "text")


def test_the_policy_names_why_a_command_cannot_be_remembered(tmp_path):
    """B: one rule for what may be remembered, and a reason in his words for
    everything else. This is the class, measured on the real functions."""
    d = str(tmp_path)
    # offline, inside his folder, exact allowlisted key: rememberable
    assert ag.remember_reason("git commit -m 'x'", "shell:git commit",
                              data_dir=d) == ""
    assert ag.remember_reason("git push origin main",
                              "shell:git push origin main",
                              data_dir=d) == "it uses the network"
    assert ag.remember_reason("cat ~/.ssh/id_rsa", "shell:cat",
                              data_dir=d) == "it touches a protected file"
    assert ag.remember_reason("rm -rf build", "", data_dir=d) == \
        "I always ask about this one"
    assert ag.remember_reason("mv a b", "", data_dir=d) == \
        "there is no exact key for it"
    # a key, but the command reaches outside his folder
    assert ag.remember_reason("cat /etc/hostname", "shell:cat",
                              data_dir=d) == "it works outside my own folder"


@pytest.mark.usefixtures("proven_sandbox")
def test_a_smart_mode_card_says_it_cannot_be_remembered(tmp_path):
    """A: the card for the canonical "always allow this" command offers no
    standing option and says why, in the card, before he answers."""
    script = [
        {"tool_calls": [("delegate_task", {"title": "t", "brief": "b"})]},
        {"content": "On it."},
        {"tool_calls": [("shell", {"command": "git push origin main"})]},
        {"content": "pushed"},
    ]
    app, srv = make_app(tmp_path, script)

    async def go():
        await app.handle({"text": "ship it", "message_id": 1})
        await _wait_card(app, "git push origin main")
        pend = next(iter(app.pending_approvals.values()))
        assert "always" not in pend["card"]["choices"], pend["card"]
        assert "session" not in pend["card"]["choices"], pend["card"]
        assert pend["card"]["remember_why"] == "it uses the network"
        assert "I ask about this one every time: it uses the network." \
            in pend["card"]["text"], pend["card"]["text"]
        cid = next(iter(app.pending_approvals))
        await app.handle({"callback_id": "cb1",
                          "data": f"ap:{cid}:once", "message_id": 99})
        for _ in range(400):
            if app.store.tasks()[0]["status"] != "running":
                break
            await asyncio.sleep(0.05)
        assert not app.store.rule_allows("shell:git push origin main")
    _run(go())
    srv.stop()


def test_a_typed_always_that_cannot_be_recorded_says_so(tmp_path):
    """A: he types "always" on a card that carries no key. He used to read
    "Approved." and nothing was recorded and nothing said so."""
    app, srv = make_app(tmp_path, [])

    async def go():
        asked = asyncio.create_task(
            app._ask_approval(app._new_request_id(), "rm -rf build", "",
                              kind="command", label="remove build",
                              no_remember="I always ask about this one"))
        for _ in range(400):
            if app.pending_approvals:
                break
            await asyncio.sleep(0.05)
        tid = next(iter(app.pending_approvals))
        await app._approval_cmd(f"/approve {tid} always",
                                {"callback_id": "cb", "message_id": 1}, True)
        await asyncio.wait_for(asked, timeout=10)
    _run(go())
    said = _texts(app)
    srv.stop()
    assert "Approved this once. I can't remember it: I always ask about " \
        "this one, so I'll ask you again next time." in said, said
    assert "Approved." != said.strip(), said


def test_a_card_that_can_be_remembered_skips_the_second_ask(tmp_path):
    """B, end to end through the real gate: a card that carries a key offers
    the standing option, the tap records the rule, and the second identical
    command runs with no card. Manual mode, because that is the mode where a
    rememberable command still cards today."""
    script = [
        {"tool_calls": [("delegate_task", {"title": "t", "brief": "b"})]},
        {"content": "On it."},
        {"tool_calls": [("shell", {"command": "git commit -m 'x'"})]},
        {"content": "committed"},
        {"tool_calls": [("shell", {"command": "git commit -m 'x'"})]},
        {"content": "committed again"},
    ]
    app, srv = make_app(tmp_path, script)
    app.cfg.approval_mode = "manual"

    async def go():
        await app.handle({"text": "commit it", "message_id": 1})
        await _wait_card(app, "git commit")
        pend = next(iter(app.pending_approvals.values()))
        assert "always" in pend["card"]["choices"], pend["card"]
        assert pend["card"]["remember_why"] == ""
        cid = next(iter(app.pending_approvals))
        await app.handle({"callback_id": "cb1",
                          "data": f"ap:{cid}:always", "message_id": 99})
        for _ in range(400):
            if app.store.tasks()[0]["status"] != "running":
                break
            await asyncio.sleep(0.05)
        assert app.store.rule_allows("shell:git commit")
        # the second identical command never cards again
        n = len([1 for k, _b in app.tg.sent if k == "text"])
        assert n >= 1
    _run(go())
    said = _texts(app)
    srv.stop()
    assert said.count("exact command:") == 1, said


def test_an_app_choice_that_cannot_be_kept_says_what_happened(tmp_path):
    """A, the app path: asking for a standing rule on a card with no key
    applies once and the answer says it was not remembered, and why."""
    app, srv = make_app(tmp_path, [])

    async def go():
        asked = asyncio.create_task(
            app._ask_approval(app._new_request_id(), "git push origin main",
                              "", kind="command", label="push",
                              no_remember="it uses the network"))
        for _ in range(400):
            if app.pending_approvals:
                break
            await asyncio.sleep(0.05)
        aid = f"ap-{next(iter(app.pending_approvals))}"
        out = app._app_approval(aid, True, "always")
        await asyncio.wait_for(asked, timeout=10)
        return out
    out = _run(go())
    srv.stop()
    assert out == {"choice": "once", "remembered": False,
                   "why": "it uses the network"}, out
    assert not app.store.rule_allows("shell:git push origin main")


def test_rules_says_what_a_standing_rule_covers(tmp_path):
    """/rules listed the rules and never said what a rule cannot cover, so a
    person reading it would believe "always" works everywhere."""
    # F (12-21): the rules readout is his_things(kind="rules"), from plain
    # words; the words he is shown are the tool's own.
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("his_things", {"kind": "rules"})]},
        {"content": "Here they are."}], "worker": []})

    async def go():
        await app.handle({"text": "what are my standing rules?",
                          "message_id": 1})
    _run(go())
    said = " ".join(_tool_results(srv))
    srv.stop()
    assert "No standing approvals." in said, said
    # since #233 a rule can also cover a tool, so "one exact command" stopped
    # being true; the sentence now says what a rule can never cover (row 144)
    assert "never covers a send, a payment, a delete" in said, said
    assert "asked every time" in said, said
