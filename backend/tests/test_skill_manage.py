"""skill_manage: create/edit/patch of learned skills by API and tool,
usage fields for the skills screen, same secret checks as skill_save."""

import json
import os

from stick import curator, tools
from test_appapi import make, req, run
from test_core import make_app

GOODBODY = "1. open the page\n2. read the price\n3. report it"


def test_create_edit_patch_roundtrip(tmp_path):
    d = str(tmp_path)
    assert curator.create(d, "Price_Check", "check a price", GOODBODY) == \
        {"name": "price-check", "state": "approved"}
    sk = curator.get(d, "price-check")
    assert sk["source"] == "owner" and sk["uses"] == 0 and sk["last_used"] is None
    curator.edit(d, "price-check", description="check one price fast")
    curator.edit(d, "price-check", body=GOODBODY + "\n4. cite the page")
    sk = curator.get(d, "price-check")
    assert sk["description"] == "check one price fast"
    assert "cite the page" in sk["body"] and sk["source"] == "owner"
    curator.patch(d, "price-check", "read the price", "read the price and tax")
    assert "price and tax" in curator.get(d, "price-check")["body"]


def test_patch_needs_unique_match(tmp_path):
    d = str(tmp_path)
    curator.create(d, "twice", "d", "step a\nstep a\nstep b")
    for find, code in (("step a", 409), ("nope", 409), ("", 400)):
        try:
            curator.patch(d, "twice", find, "x")
            assert False
        except curator.CuratorError as e:
            assert e.status == code
    curator.patch(d, "twice", "step b", "step c")
    assert "step c" in curator.get(d, "twice")["body"]


def test_secret_checks_on_every_write(tmp_path):
    d = str(tmp_path)
    for kw in ({"description": "api_key = abc123", "body": GOODBODY},
               {"description": "ok", "body": "password is hunter2"},
               {"description": "ok", "body": "card 4111 1111 1111 1111"}):
        try:
            curator.create(d, "bad", **kw)
            assert False
        except curator.CuratorError as e:
            assert e.status == 400
    curator.create(d, "fine", "ok", GOODBODY)
    for fn in (lambda: curator.edit(d, "fine", body="my pin is 4821"),
               lambda: curator.edit(d, "fine", description="password: x"),
               lambda: curator.patch(d, "fine", "open the page",
                                     "login with password is abc")):
        try:
            fn()
            assert False
        except curator.CuratorError as e:
            assert e.status == 400
    assert "hunter" not in curator.get(d, "fine")["body"]
    assert "pin" not in curator.get(d, "fine")["body"]


def test_validation_and_limits(tmp_path):
    d = str(tmp_path)
    for name, desc, body in (("", "d", "b"), ("Bad Name!", "d", "b"),
                             ("x", "", "b"), ("x", "d", " "),
                             ("x", "d", "b" * 7000), ("../evil", "d", "b")):
        try:
            curator.create(d, name, desc, body)
            assert False, (name, desc)
        except curator.CuratorError as e:
            assert e.status == 400
    curator.create(d, "dup", "d", "b")
    try:
        curator.create(d, "dup", "d", "b")
        assert False
    except curator.CuratorError as e:
        assert e.status == 409
    for i in range(curator.MAX_LEARNED - 1):
        curator.create(d, f"s{i}", "d", "b")
    try:
        curator.create(d, "overflow", "d", "b")
        assert False
    except curator.CuratorError as e:
        assert e.status == 400


def test_bundled_skills_are_read_only(tmp_path):
    d = str(tmp_path)
    bundled = [i for i in curator.listing(d) if i["state"] == "bundled"]
    assert bundled
    n = bundled[0]["name"]
    for fn in (lambda: curator.edit(d, n, body="x"),
               lambda: curator.create(d, n, "d", "b")):
        try:
            fn()
            assert False
        except curator.CuratorError as e:
            assert e.status in (404, 409)
    assert curator.get(d, n)["source"] == "bundled"


def test_usage_counts_from_skill_read_and_context(tmp_path):
    app, srv = make_app(tmp_path, [])
    d = str(tmp_path)
    ctx = tools.ToolContext(app.cfg, app.store)
    curator.create(d, "store-hours-check", "check store opening hours", GOODBODY)
    out = run(tools.run_tool("skill_read", {"name": "store-hours-check"}, ctx))
    assert "open the page" in out
    run(tools.run_tool("skill_read", {"name": "store-hours-check"}, ctx))
    sk = curator.get(d, "store-hours-check")
    assert sk["uses"] == 2 and sk["last_used"]
    # offered as context only when curated; owner-made skills stay on skill_read
    assert curator.context_for(d, "check store opening hours today") == ""
    assert curator.delete(d, "store-hours-check")
    assert "store-hours-check" not in curator._meta(d)
    srv.stop()


def test_context_use_is_counted_for_curated(tmp_path):
    d = str(tmp_path)
    os.makedirs(os.path.join(d, "skills", "drafts"), exist_ok=True)
    curator._write(os.path.join(curator.drafts_dir(d), "phone-price-check.md"),
                   "phone-price-check", "Repeat of: phone price check",
                   "[curated, draft]", "curator", "1. web_search\n2. web_fetch")
    curator.approve(d, "phone-price-check")
    assert "web_search" in curator.context_for(d, "do a phone price check")
    assert curator.get(d, "phone-price-check")["uses"] == 1


def test_skill_manage_tool(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    d = str(tmp_path)

    def call(**a):
        return run(tools.run_tool("skill_manage", a, ctx))
    assert "ok" in call(action="create", name="tool-made", description="d",
                        body=GOODBODY)
    assert curator.get(d, "tool-made")["source"] == "worker"
    assert "ok" in call(action="patch", name="tool-made",
                        find="read the price", replace="read it")
    assert "ok" in call(action="edit", name="tool-made", description="new d")
    assert call(action="create", name="leak", description="d",
                body="api_key = abc").startswith("refused")
    assert call(action="patch", name="tool-made", find="zzz",
                replace="y").startswith("error")
    assert call(action="edit", name="ghost", body="x").startswith("error")
    assert "must be" in call(action="nuke", name="tool-made")
    assert any(t["function"]["name"] == "skill_manage" for t in tools.WORKER_TOOLS)
    srv.stop()


def test_endpoints_manage_and_list_fields(tmp_path):
    d = str(tmp_path)

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, b = await req(api, "POST", "/v1/skills", {
            "name": "from-app", "description": "made in the app",
            "body": GOODBODY})
        assert s == 200 and json.loads(b)["state"] == "approved"
        s, b = await req(api, "POST", "/v1/skills", {
            "name": "from-app", "description": "x", "body": "y"})
        assert s == 409
        s, b = await req(api, "POST", "/v1/skills", {
            "name": "leaky", "description": "x", "body": "password: abc"})
        assert s == 400
        s, b = await req(api, "PUT", "/v1/skills/from-app",
                         {"description": "edited in the app"})
        assert s == 200
        s, b = await req(api, "PATCH", "/v1/skills/from-app",
                         {"find": "read the price", "replace": "read it"})
        assert s == 200
        s, b = await req(api, "PATCH", "/v1/skills/from-app",
                         {"find": "missing", "replace": "x"})
        assert s == 409
        s, b = await req(api, "PUT", "/v1/skills/from-app", {"body": "pin is 55"})
        assert s == 400
        s, b = await req(api, "PUT", "/v1/skills/ghost", {"body": "x"})
        assert s == 404
        s, b = await req(api, "PUT", "/v1/skills/from-app", {})
        assert s == 400
        s, b = await req(api, "GET", "/v1/skills")
        mine = [x for x in json.loads(b)["skills"] if x["name"] == "from-app"][0]
        assert mine["source"] == "owner" and mine["uses"] == 0
        assert mine["last_used"] is None and mine["state"] == "approved"
        assert mine["description"] == "edited in the app"
        s, b = await req(api, "GET", "/v1/skills/from-app")
        assert "read it" in json.loads(b)["skill"]["body"]
        s, _ = await req(api, "PUT", "/v1/skills", {"x": 1})
        assert s == 405
        s, _ = await req(api, "PUT", "/v1/skills/from-app", token=None)
        assert s == 401
        await api.stop()
    run(go())
