"""Row 79: agent-to-agent requests, the minimum honest version.

Off by default; pinned peers only; identity before parsing; every tool through
tools.tool_allowed with a chat turn's context; anything mutating waits for the
owner's card; every refusal says why and of which kind. Fakes and loopback
only: the runner is a fake, the server listens on 127.0.0.1 port 0.
"""

import asyncio
import json
import sys

from solus import appapi, config, mcp_auth, tools
from solus.appapi import AppAPI
from solus.store import Store

KEY = "peer-key-for-tests-only"
PIN = mcp_auth.pin_of(KEY)


def run(coro):
    return asyncio.run(coro)


class Cfg:
    data_dir = "."
    a2a_enabled = True
    a2a_peers = [{"name": "calbot", "pin": PIN}]


def gateway(tmp_path, peers=None, cards=None, ran=None):
    from solus import a2a
    cfg = Cfg()
    if peers is not None:
        cfg.a2a_peers = peers
    seen = ran if ran is not None else []

    async def runner(name, args, ctx):
        seen.append((name, args, ctx))
        return f"ran {name}"

    card = None
    if cards is not None:
        def card(aid, summary):
            cards.append((aid, summary))
    return a2a.Gateway(cfg, Store(str(tmp_path)),
                       a2a.load_peers(cfg.a2a_peers), card=card,
                       runner=runner)


def hdr(name="calbot", key=KEY):
    h = {}
    if name is not None:
        h["x-a2a-peer"] = name
    if key is not None:
        h["authorization"] = f"Bearer {key}"
    return h


def env(*tool_names, task="t1", peer="calbot", goal="help him"):
    return json.dumps({"peer": peer, "task": {"id": task, "goal": goal},
                       "tools": [{"name": n, "args": {"x": 1}}
                                 for n in tool_names]}).encode()


def _refused(payload, kind):
    assert payload["ok"] is False and payload["state"] == "refused", payload
    r = payload["refusal"]
    assert r["kind"] == kind, payload
    assert isinstance(r["reason"], str) and len(r["reason"]) > 10, payload
    return r["reason"]


def load_cfg(tmp_path, **extra):
    """A real config file through config.load. The provider is a name on a
    .test host and is never called."""
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "paths": {"data": str(data)},
        "services": {"app_api": True},
        "providers": [{"name": "nim", "base_url": "https://nim.test/v1",
                       "model": "m", "api_key_env": "NIM_KEY"}],
        **extra}))
    return config.load(str(path))


# ---- off by default ----

def test_off_by_default_nothing_is_built_or_answered(tmp_path, monkeypatch):
    cfg = load_cfg(tmp_path)
    assert cfg.a2a_enabled is False and cfg.a2a_peers == []
    # the module is not even imported by a default register(): forget it
    # entirely first, or a `from . import a2a` would find the old attribute
    import solus
    monkeypatch.delitem(sys.modules, "solus.a2a", raising=False)
    monkeypatch.delattr(solus, "a2a", raising=False)
    cfg.app_port = 0

    class App:
        store = Store(str(tmp_path))

        async def handle(self, item):
            pass
    app = App()
    app.cfg = cfg
    api = appapi.register(app)
    assert api.a2a is None
    assert "solus.a2a" not in sys.modules
    from solus import a2a
    assert a2a.build(cfg, app.store) is None

    async def go():
        api.token = "tok"
        await api.start()
        try:
            # a peer with no app token meets the owner's door, not a gateway
            s, _ = await req(api, "POST", "/a2a", env("convert"),
                             headers=hdr())
            assert s == 401
            s, _ = await req(api, "POST", "/a2a", env("convert"),
                             headers={"x-a2a-peer": "calbot"}, token="tok")
            assert s == 404
        finally:
            await api.stop()
    run(go())


def test_the_flag_and_peers_load_from_config(tmp_path):
    cfg = load_cfg(tmp_path, a2a={"enabled": True, "peers": [
        {"name": "calbot", "pin": PIN}, {"name": "broken", "pin": "x"}]})
    assert cfg.a2a_enabled is True
    from solus import a2a
    g = a2a.build(cfg, Store(str(tmp_path)))
    assert g is not None and g.peers == {"calbot": PIN}   # bad pin dropped


# ---- identity before anything is parsed ----

def test_with_no_peer_pinned_every_request_is_refused_and_nothing_runs(
        tmp_path, monkeypatch):
    from solus import a2a
    parsed = []
    monkeypatch.setattr(a2a, "parse_envelope",
                        lambda b: parsed.append(b) or {})
    ran, cards = [], []
    g = gateway(tmp_path, peers=[], ran=ran, cards=cards)
    for body in (env("convert"), env("write_file"), b"{not json"):
        s, p = run(g.submit(hdr(), body))
        assert s == 403
        assert "no peer is pinned" in _refused(p, "policy")
    assert parsed == [] and ran == [] and cards == [] and g.tasks == {}


def test_an_unpinned_peer_is_refused_before_its_body_is_parsed(
        tmp_path, monkeypatch):
    from solus import a2a
    parsed = []
    monkeypatch.setattr(a2a, "parse_envelope",
                        lambda b: parsed.append(b) or {})
    ran = []
    g = gateway(tmp_path, ran=ran)
    for h in (hdr(key="wrong-key"), hdr(name="stranger"), hdr(key=None),
              hdr(name=None), {}):
        s, p = run(g.submit(h, b"\x00 not even json"))
        assert s == 403
        assert "not pinned" in _refused(p, "policy")
    assert parsed == [] and ran == [] and g.tasks == {}


# ---- the policy gate a chat turn passes ----

def test_a_pinned_peer_outside_the_policy_is_refused_inside_it_runs(tmp_path):
    ran = []
    g = gateway(tmp_path, ran=ran)
    # agent_settings is in a group a chat turn does not carry by default
    s, p = run(g.submit(hdr(), env("convert", "agent_settings", task="a")))
    assert s == 403
    assert "agent_settings" in _refused(p, "policy")
    assert ran == []                    # one bad tool stops the whole task

    s, p = run(g.submit(hdr(), env("convert", task="b")))
    assert s == 200 and p["state"] == "done", p
    assert p["results"] == [{"name": "convert", "result": "ran convert"}]
    (name, args, ctx), = ran
    assert (name, args) == ("convert", {"x": 1})
    # the context is a chat turn's, not a wider one
    assert ctx.enabled_toolsets == tools.front_default_toolsets()
    assert ctx.owner_ask == ""
    assert tools.admin_gate(ctx) is True

    # and the peer can read its own task back, nobody else's
    s, p = g.status(hdr(), "b")
    assert s == 200 and p["state"] == "done"
    s, p = g.status(hdr(key="nope"), "b")
    assert s == 403 and _refused(p, "policy")


def test_a_tool_the_chat_turn_door_hides_is_refused_before_any_card(tmp_path):
    """tool_allowed alone says yes to the admin block, need_access and the
    shell with the switch off; the door run_tool reads for a model's call
    (tool_offered) says no. A peer must meet that door at submit, not after
    the owner has already been asked to approve something that cannot run."""
    from solus import a2a
    ran, cards = [], []
    g = gateway(tmp_path, ran=ran, cards=cards)
    g.cfg.shell_enabled = False
    for i, name in enumerate(("memory_file", "skills_admin", "need_access",
                              "shell", "start_command")):
        assert tools.tool_allowed(
            name, a2a.chat_turn_ctx(g.cfg, g.store, "calbot")), name
        s, p = run(g.submit(hdr(), env(name, task=f"h{i}")))
        assert s == 403, (name, p)
        assert name in _refused(p, "policy")
    assert ran == [] and cards == []


def test_the_owners_deny_list_is_named_in_the_refusal(tmp_path):
    ran = []
    g = gateway(tmp_path, ran=ran)
    tools.set_deny_policy(["conv*"])
    try:
        s, p = run(g.submit(hdr(), env("convert")))
    finally:
        tools.set_deny_policy([])
    assert s == 403
    assert "conv*" in _refused(p, "policy")
    assert ran == []


# ---- mutating requests wait for his card ----

def test_a_mutating_request_cards_the_owner_and_has_no_effect_until_yes(
        tmp_path):
    ran, cards = [], []
    g = gateway(tmp_path, ran=ran, cards=cards)
    s, p = run(g.submit(hdr(), env("write_file", goal="save a note")))
    assert s == 202 and p["state"] == "awaiting_approval", p
    assert ran == []
    (aid, summary), = cards
    assert "calbot" in summary and "write_file" in summary
    assert g.owns(aid) and [c["approval"]["id"] for c in g.pending_cards()] \
        == [aid]
    assert run(g.decide(aid, True)) is True
    assert [r[0] for r in ran] == ["write_file"]
    s, p = g.status(hdr(), "t1")
    assert p["state"] == "done"
    assert run(g.decide(aid, True)) == "answered"
    assert len(ran) == 1 and g.pending_cards() == []


def test_a_declined_card_refuses_and_runs_nothing(tmp_path):
    ran, cards = [], []
    g = gateway(tmp_path, ran=ran, cards=cards)
    run(g.submit(hdr(), env("write_file")))
    (aid, _), = cards
    assert run(g.decide(aid, False)) is True
    s, p = g.status(hdr(), "t1")
    assert "declined" in _refused(p, "policy")
    assert ran == []


def test_with_no_card_to_show_him_a_mutating_request_is_refused(tmp_path):
    ran = []
    g = gateway(tmp_path, ran=ran)            # no card hook
    s, p = run(g.submit(hdr(), env("write_file")))
    assert s == 403 and "approval card" in _refused(p, "policy")
    assert ran == []


# ---- every refusal says why, and which kind ----

def test_a_broken_request_is_a_fault_not_a_policy(tmp_path):
    g = gateway(tmp_path)
    cases = [
        (b"{nope", 400, "JSON"),
        (b"[]", 400, "object"),
        (json.dumps({"peer": "calbot", "tools": [{"name": "convert"}]})
         .encode(), 400, "task"),
        (json.dumps({"peer": "calbot", "task": {"id": "x"}, "tools": []})
         .encode(), 400, "no tools"),
        (env("convert", peer="someone-else"), 400, "different peer"),
    ]
    for body, status, word in cases:
        s, p = run(g.submit(hdr(), body))
        assert s == status, (body, p)
        assert word in _refused(p, "fault"), (body, p)
    s, p = run(g.submit(hdr(), env("convert", task="dup")))
    assert s == 200
    s, p = run(g.submit(hdr(), env("convert", task="dup")))
    assert s == 409 and "already used" in _refused(p, "fault")


# ---- end to end over loopback, through the app API ----

async def req(api, method, path, body=None, token=None, headers=None):
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    data = body if isinstance(body, bytes) else (
        json.dumps(body).encode() if body is not None else b"")
    h = {"Host": "x", "Content-Length": str(len(data))}
    if token is not None:
        h["Authorization"] = f"Bearer {token}"
    for k, v in (headers or {}).items():
        h["Authorization" if k == "authorization" else k] = v
    w.write((f"{method} {path} HTTP/1.1\r\n"
             + "".join(f"{k}: {v}\r\n" for k, v in h.items())
             + "\r\n").encode() + data)
    await w.drain()
    resp = await r.read()
    w.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    return int(head.split()[1]), (json.loads(payload) if payload else {})


def test_over_loopback_a_peer_runs_a_read_and_his_card_gates_a_write(
        tmp_path):
    from solus import a2a

    async def go():
        st = Store(str(tmp_path))
        api = AppAPI(st, str(tmp_path), on_message=lambda i: None,
                     token="tok", port=0)
        ran = []

        async def runner(name, args, ctx):
            ran.append(name)
            return "ok"
        api.a2a = a2a.build(Cfg(), st, emit=api.emit, runner=runner)
        await api.start()
        try:
            # the owner's token is not a peer identity
            s, p = await req(api, "POST", "/a2a", env("convert"),
                             token="tok")
            assert s == 403 and _refused(p, "policy")
            s, p = await req(api, "POST", "/a2a", env("convert", task="r"),
                             headers=hdr())
            assert s == 200 and p["state"] == "done" and ran == ["convert"]
            s, p = await req(api, "POST", "/a2a", env("write_file", task="w"),
                             headers=hdr())
            assert s == 202 and p["state"] == "awaiting_approval"
            assert ran == ["convert"]
            # the card reached the owner's event stream and pending list
            ev = [e for e in api.events_since(0) if e["type"] == "approval"]
            aid = ev[-1]["approval"]["id"]
            s, p = await req(api, "GET", "/v1/approval/pending", token="tok")
            assert aid in [a["approval"]["id"] for a in p["approvals"]]
            # a peer cannot answer its own card: that door is the owner's
            s, _ = await req(api, "POST", "/v1/approval",
                             {"id": aid, "decision": "yes"}, headers=hdr())
            assert s == 401 and ran == ["convert"]
            s, _ = await req(api, "POST", "/v1/approval",
                             {"id": aid, "decision": "yes"}, token="tok")
            assert s == 200 and ran == ["convert", "write_file"]
            s, p = await req(api, "GET", "/a2a/task/w", headers=hdr())
            assert s == 200 and p["state"] == "done"
            s, _ = await req(api, "POST", "/v1/approval",
                             {"id": aid, "decision": "yes"}, token="tok")
            assert s == 409
        finally:
            await api.stop()
    run(go())
