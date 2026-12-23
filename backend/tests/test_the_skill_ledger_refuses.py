"""The skill ledger's undo fails closed.

main 12-17: a skill mutation can be undone, and the undo fails closed. So the
test that matters is the rollback that REFUSES, not the rollback that works:
the happy path is one case below, and the rest are the ways an undo must stop.
Each drives the real mutation path (curator.create/edit/delete, the tool) so
the ledger is exercised where it is actually written.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_core import make_app, run          # noqa: E402
from stick import tools, curator, skillledger   # noqa: E402


def _body(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _skill(d, name="pdf-fill"):
    return os.path.join(curator.approved_dir(d), name + ".md")


def test_a_rollback_refuses_when_the_skill_changed_after_the_entry(tmp_path):
    """The one that matters. The ledger recorded an edit; then the skill was
    changed behind its back. Undoing the recorded edit now would silently
    throw away the later change, so it refuses and touches nothing."""
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    curator.edit(d, "pdf-fill", body="1. open\n2. fill\n3. save\n")
    entry = skillledger.list_entries(d, 1)[0]
    assert entry["action"] == "edit"
    with open(_skill(d), "a", encoding="utf-8") as f:
        f.write("4. an edit the ledger never saw\n")
    before = _body(_skill(d))
    ok, why = skillledger.rollback_entry(d, entry["id"])
    assert ok is False and why.startswith("refusing rollback"), why
    assert "pdf-fill" in why and "changed since" in why
    assert _body(_skill(d)) == before, "a refused rollback must not write"


def test_a_rollback_that_works_restores_the_old_body(tmp_path):
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    old = _body(_skill(d))
    curator.edit(d, "pdf-fill", body="1. open\n2. fill\n3. save\n")
    entry = skillledger.list_entries(d, 1)[0]
    ok, why = skillledger.rollback_entry(d, entry["id"])
    assert ok is True, why
    assert _body(_skill(d)) == old
    assert skillledger.list_entries(d, 1)[0]["action"] == "rollback"


def test_a_rollback_resurrects_a_deleted_skill(tmp_path):
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    old = _body(_skill(d))
    assert curator.delete(d, "pdf-fill") is True
    assert not os.path.exists(_skill(d))
    entry = skillledger.list_entries(d, 1)[0]
    assert entry["action"] == "delete"
    ok, why = skillledger.rollback_entry(d, entry["id"])
    assert ok is True, why
    assert _body(_skill(d)) == old


def test_a_missing_blob_refuses_and_changes_nothing(tmp_path):
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    curator.edit(d, "pdf-fill", body="1. open\n2. fill\n3. save\n")
    entry = skillledger.list_entries(d, 1)[0]
    now = _body(_skill(d))
    for item in entry["before"]:
        blob = os.path.join(skillledger.blobs_dir(d), item["sha256"])
        if os.path.exists(blob):
            os.remove(blob)
    ok, why = skillledger.rollback_entry(d, entry["id"])
    assert ok is False and "missing or corrupt" in why, why
    assert _body(_skill(d)) == now


def test_an_unknown_entry_refuses(tmp_path):
    ok, why = skillledger.rollback_entry(str(tmp_path), "nosuchentry")
    assert ok is False and "no ledger entry" in why


def test_an_entry_pointing_outside_the_tree_is_not_a_write_primitive(tmp_path):
    """A hand-edited ledger line must not become a way to write anywhere."""
    d = str(tmp_path)
    os.makedirs(os.path.dirname(skillledger.ledger_path(d)), exist_ok=True)
    victim = os.path.join(str(tmp_path), "victim.txt")
    with open(victim, "w") as f:
        f.write("keep me")
    with open(skillledger.ledger_path(d), "a", encoding="utf-8") as f:
        f.write('{"id": "abc123", "ts": "2026-12-17T00:00:00Z", "actor": "user",'
                ' "action": "edit", "skill": "pdf-fill", "evidence": {},'
                ' "before": [{"path": "../../victim.txt", "sha256": "'
                + "0" * 64 + '"}], "after": []}\n')
    ok, why = skillledger.rollback_entry(d, "abc123")
    assert ok is False and "not a skill file" in why, why
    assert _body(victim) == "keep me"


def test_a_mutation_still_lands_when_the_ledger_cannot_be_written(tmp_path):
    """Telemetry, not a gate: a ledger that cannot be written costs an audit
    line, never the edit."""
    d = str(tmp_path)
    os.makedirs(skillledger.blobs_dir(d), exist_ok=True)
    os.chmod(skillledger.blobs_dir(d), 0o500)
    try:
        curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    finally:
        os.chmod(skillledger.blobs_dir(d), 0o700)
    assert os.path.exists(_skill(d))


def test_undo_from_chat_asks_the_owner(tmp_path):
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    old = _body(_skill(d))
    curator.edit(d, "pdf-fill", body="1. open\n2. fill\n3. save\n")
    entry = skillledger.list_entries(d, 1)[0]
    app, srv = make_app(tmp_path, [{"content": "x"}])
    ctx = tools.ToolContext(app.cfg, app.store)
    # skills_admin is behind the admin switch (12-18): the switch reveals
    # FRONT_ADMIN, and the gate is closed by default. These tests are about
    # the ledger's refusals, not about the switch, so the turn they build is
    # a front turn with the admin block open - the only kind that can reach
    # the tool at all.
    ctx.enabled_toolsets = set(tools.front_default_toolsets()) | {"admin"}
    asked = []

    async def refuse(summary, action_key="", **kw):
        asked.append(summary)
        return False
    app._ask_request = refuse
    out = run(tools.run_tool("skills_admin", {"action": "rollback",
                                             "entry": entry["id"]}, ctx, app=app))
    assert out.startswith("denied"), out
    assert len(asked) == 1 and "pdf-fill" in asked[0]
    assert _body(_skill(d)) != old, "a denied undo must not have been applied"

    async def allow(summary, action_key="", **kw):
        asked.append(summary)
        return True
    app._ask_request = allow
    out = run(tools.run_tool("skills_admin", {"action": "rollback",
                                             "entry": entry["id"]}, ctx, app=app))
    assert out.startswith("undid"), out
    assert _body(_skill(d)) == old
    srv.stop()


def test_undo_without_a_card_is_refused(tmp_path):
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    curator.edit(d, "pdf-fill", body="1. open\n2. fill\n3. save\n")
    entry = skillledger.list_entries(d, 1)[0]
    now = _body(_skill(d))
    app, srv = make_app(tmp_path, [{"content": "x"}])
    ctx = tools.ToolContext(app.cfg, app.store)
    # skills_admin is behind the admin switch (12-18): the switch reveals
    # FRONT_ADMIN, and the gate is closed by default. These tests are about
    # the ledger's refusals, not about the switch, so the turn they build is
    # a front turn with the admin block open - the only kind that can reach
    # the tool at all.
    ctx.enabled_toolsets = set(tools.front_default_toolsets()) | {"admin"}
    out = run(tools.run_tool("skills_admin", {"action": "rollback",
                                             "entry": entry["id"]}, ctx, app=None))
    assert out.startswith("error") and "card" in out, out
    assert _body(_skill(d)) == now
    srv.stop()


def test_history_lists_what_changed(tmp_path):
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    curator.edit(d, "pdf-fill", body="1. open\n2. fill\n3. save\n")
    app, srv = make_app(tmp_path, [{"content": "x"}])
    ctx = tools.ToolContext(app.cfg, app.store)
    # skills_admin is behind the admin switch (12-18): the switch reveals
    # FRONT_ADMIN, and the gate is closed by default. These tests are about
    # the ledger's refusals, not about the switch, so the turn they build is
    # a front turn with the admin block open - the only kind that can reach
    # the tool at all.
    ctx.enabled_toolsets = set(tools.front_default_toolsets()) | {"admin"}
    out = run(tools.run_tool("skills_admin", {"action": "history"}, ctx, app=app))
    assert "edit" in out and "pdf-fill" in out and "create" in out, out
    srv.stop()


# ---- the routes: a rollback the screen can reach -------------------------

def _api(tmp_path, **kw):
    sys.path.insert(0, os.path.dirname(__file__))
    from test_appapi import make, req
    return make(tmp_path, **kw), req


def test_the_history_route_lists_entries(tmp_path):
    import json
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    curator.edit(d, "pdf-fill", body="1. open\n2. fill\n3. save\n")
    (api, _got), req = _api(tmp_path)

    async def go():
        await api.start()
        s, b = await req(api, "GET", "/v1/skills/history")
        o = json.loads(b)
        assert s == 200 and o["ok"]
        acts = [e["action"] for e in o["entries"]]
        assert "edit" in acts and "create" in acts, acts
    run(go())


def test_a_create_through_the_route_is_recorded_as_the_owner(tmp_path):
    """The process is ours, the decision is his: an app write says "user"."""
    import json
    d = str(tmp_path)
    (api, _got), req = _api(tmp_path)

    async def go():
        await api.start()
        s, b = await req(api, "POST", "/v1/skills",
                         {"name": "pdf-fill", "description": "Fill a pdf",
                          "body": "1. open\n2. fill\n"})
        assert s == 200, b
        entry = skillledger.list_entries(d, 1)[0]
        assert entry["action"] == "create" and entry["actor"] == "user", entry
    run(go())


def test_the_rollback_route_reports_the_ledgers_refusal_verbatim(tmp_path):
    import json
    (api, _got), req = _api(
        tmp_path, on_skill_rollback=lambda eid: (
            False, "refusing rollback: the skill has changed since that entry"))

    async def go():
        await api.start()
        s, b = await req(api, "POST", "/v1/skills/rollback", {"entry": "abc123"})
        o = json.loads(b)
        assert s == 409, (s, b)
        assert "the skill has changed since that entry" in (o.get("error") or b)
    run(go())


def test_the_rollback_route_without_a_hook_is_refused(tmp_path):
    (api, _got), req = _api(tmp_path)

    async def go():
        await api.start()
        s, _b = await req(api, "POST", "/v1/skills/rollback", {"entry": "abc123"})
        assert s == 404
        s, _b = await req(api, "POST", "/v1/skills/rollback", {})
        assert s == 400
    run(go())


def test_the_app_hook_asks_the_owner_then_undoes(tmp_path):
    d = str(tmp_path)
    curator.create(d, "pdf-fill", "Fill a pdf form", "1. open\n2. fill\n")
    old = _body(_skill(d))
    curator.edit(d, "pdf-fill", body="1. open\n2. fill\n3. save\n")
    entry = skillledger.list_entries(d, 1)[0]
    app, srv = make_app(tmp_path, [{"content": "x"}])
    asked = []

    async def yes(summary, action_key="", **kw):
        asked.append(summary)
        return True
    app._ask_request = yes
    ok, why = run(app._app_skill_rollback(entry["id"]))
    assert ok is True, why
    assert asked and "pdf-fill" in asked[0]
    assert _body(_skill(d)) == old
    srv.stop()
