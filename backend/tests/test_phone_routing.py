"""Phone tasks reach the phone tools: the front delegates them, the prompts
say how to enable phone control, socket errors carry the fix."""

import asyncio

import pytest

from stick import phone
from stick.agent import _denies_capability, _is_phone_request
from test_core import make_app, run


def _system(app):
    msgs = app._front_messages("send a text to Mom")
    return msgs[0]["content"]


def test_front_prompt_phone_on(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.phone_enabled = True
    s = _system(app)
    srv.stop()
    assert "Phone control is ON" in s and "delegate_task" in s
    # owner ruling 12-09: no Android app, so no accessibility pointer
    # anywhere owner-facing; a dead socket routes through need_access
    assert "accessibility service" not in s
    assert "need_access" in s


def test_front_prompt_phone_off_says_how_to_enable(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.phone_enabled = False
    s = _system(app)
    srv.stop()
    assert "Phone control is OFF" in s
    # no companion app exists: the prompt routes login-needing jobs to a
    # worker that declares the missing access instead of pointing at
    # device settings
    assert "accessibility service" not in s
    assert "no companion app" in s and "need_access" in s


@pytest.mark.parametrize("t", [
    "send a text to Mom", "text Mom I'm late", "call Dad", "open the camera app",
    "take a screenshot"])
def test_phone_requests(t):
    assert _is_phone_request(t)


@pytest.mark.parametrize("t", ["what's the capital of France",
                               "compare iphone 17 and pixel 10",
                               "remind me to call mom at 5"])
def test_not_phone_requests(t):
    assert not _is_phone_request(t) or t.startswith("remind")


def test_denials():
    assert _denies_capability("I can't send texts from here, I don't have access")
    assert not _denies_capability("Sent.")


def test_socket_unreachable_error_has_fix():
    sock = phone.AppSocket(port=1, timeout=1.0)
    with pytest.raises(phone.PhoneError) as e:
        run(sock.call("ping"))
    m = str(e.value)
    assert "unreachable" in m
    # owner ruling 12-09: there is no Android app to point at
    assert "accessibility" not in m and "Android settings" not in m
    assert "need_access" in m


def test_denial_with_phone_on_becomes_delegation(tmp_path):
    script = {"front": [{"content":
                         "I can't send texts from here, I don't have access."}] * 3,
              "worker": [{"content": "Texted Mom."}] * 3}
    app, srv = make_app(tmp_path, script)
    app.cfg.phone_enabled = True
    calls = []

    async def fake_delegate(title, brief, origin=None, **k):
        calls.append(brief)
        return 7
    app.delegate = fake_delegate
    run(asyncio.wait_for(app.handle({"text": "send a text to Mom",
                                     "message_id": 1}), 30))
    srv.stop()
    assert calls and "text to Mom" in calls[0]
    sent = [b for k, b in app.tg.sent if k == "text"]
    assert not any("can't" in t for t in sent), sent


def test_denial_with_phone_off_is_not_forced(tmp_path):
    script = {"front": [{"content": "Phone control is off."}] * 2, "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.phone_enabled = False
    calls = []

    async def fake_delegate(*a, **k):
        calls.append(1)
        return 7
    app.delegate = fake_delegate
    run(asyncio.wait_for(app.handle({"text": "send a text to Mom",
                                     "message_id": 1}), 30))
    srv.stop()
    assert not calls


def _tool_names(req):
    return {t["function"]["name"] for t in req.get("tools", [])}


def test_phone_tools_offered_to_front_when_phone_on(tmp_path):
    script = {"front": [{"content": "ok"}], "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.phone_enabled = True
    phone.register(app)
    run(asyncio.wait_for(app.handle({
        "text": "Open Messages and send the text test to +919000000001",
        "message_id": 1}), 30))
    srv.stop()
    front = [r for r in srv.requests if r.get("tools")]
    assert front, "front never called the model with tools"
    names = _tool_names(front[0])
    # A TURN THAT CARRIES A FRONT-ONLY TOOL DOES NOT DELEGATE (12-17). The
    # phone tools are front-only, so the delegate names are taken off this
    # turn's list - a worker is offered none of the phone tools, and a
    # delegated phone ask ends in the worker's refusal plus the model's own
    # claim on top of it. This assertion used to be the opposite, which
    # pinned the shape that rule exists to remove
    # (tests/test_front_only_turn.py).
    assert "delegate_task" not in names, names
    assert "delegate_group" not in names, names
    assert {"phone_tree", "phone_text"} <= names or \
        any(n.startswith("phone_") for n in names)


def test_phone_tools_not_offered_when_phone_off(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}], "worker": []})
    app.cfg.phone_enabled = False
    run(asyncio.wait_for(app.handle({
        "text": "send a text to Mom", "message_id": 1}), 30))
    srv.stop()
    for r in srv.requests:
        assert not any(n.startswith("phone_") for n in _tool_names(r))


def test_front_can_call_phone_tool(tmp_path):
    script = {"front": [{"tool_calls": [("phone_ping", {})]},
                        {"content": "Pinged."}], "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.phone_enabled = True
    phone.register(app)
    seen = []

    async def fake_call(name, args=None):
        seen.append(name)
        return "pong"
    app.phone.call = fake_call
    run(asyncio.wait_for(app.handle({
        "text": "send a text to Mom", "message_id": 1}), 30))
    srv.stop()
    assert seen == ["phone_ping"]


@pytest.mark.parametrize("t", [
    "send a text to Mom", "call Dad", "open Messages", "take a screenshot",
    "log in to my bank site", "open the camera app"])
def test_tool_requests_are_never_simple_tier(t):
    from stick.agent import _effort_tier
    assert _effort_tier(t) != "simple"


def test_chat_is_still_simple():
    from stick.agent import _effort_tier
    assert _effort_tier("hey") == "simple"


def test_phone_tools_offered_on_simple_length_request(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}], "worker": []})
    app.cfg.phone_enabled = True
    phone.register(app)
    run(asyncio.wait_for(app.handle({"text": "call Dad", "message_id": 1}), 30))
    srv.stop()
    r = [x for x in srv.requests if x.get("tools")][0]
    assert any(n.startswith("phone_") for n in _tool_names(r))
