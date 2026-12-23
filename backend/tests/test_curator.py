"""Skill curator: drafts after multi-step tasks, approve/delete over
/v1/skills, approved skills offered to workers, no secrets in skills."""

import asyncio
import json
import os

from stick import curator
from stick.store import Store
from test_appapi import make, req, run
from test_core import make_app


def _task(st, title, calls):
    tid = st.task_create(title, "brief")
    for name, args, ok in calls:
        st.audit_add(f"worker#{tid}", name, json.dumps(args), ok)
    return tid


GOOD = [("web_search", {"query": "best budget phone india"}, True),
        ("web_fetch", {"url": "https://www.gsmarena.com/x.php"}, True),
        ("web_fetch", {"url": "https://www.smartprix.com/y"}, True),
        ("pdf", {"kind": "prose", "title": "T", "body": "b"}, True),
        ("file_done", {"path": "r.pdf"}, True)]


def test_draft_after_multistep_success(tmp_path):
    st = Store(str(tmp_path))
    tid = _task(st, "Compare budget phones India", GOOD)
    name = curator.propose(st, str(tmp_path), tid,
                           "Compare budget phones India", "done")
    assert name == "compare-budget-phones-india"
    sk = curator.get(str(tmp_path), name)
    assert sk["state"] == "draft"
    assert "web_search (best budget phone india)" in sk["body"]
    assert "gsmarena.com" in sk["body"]
    assert "file_done" not in sk["body"]


def test_no_draft_for_short_failed_or_single_tool_tasks(tmp_path):
    st = Store(str(tmp_path))
    d = str(tmp_path)
    t1 = _task(st, "quick lookup thing", GOOD[:2])
    assert curator.propose(st, d, t1, "quick lookup thing", "done") is None
    t2 = _task(st, "failed big task", GOOD)
    assert curator.propose(st, d, t2, "failed big task", "failed") is None
    t3 = _task(st, "only searches here", [("web_search", {"query": f"q{i}"}, True)
                                        for i in range(6)])
    assert curator.propose(st, d, t3, "only searches here", "done") is None
    t4 = _task(st, "saved already thing", GOOD + [("skill_save", {}, True)])
    assert curator.propose(st, d, t4, "saved already thing", "done") is None
    assert [i for i in curator.listing(d) if i["state"] != "bundled"] == []


def test_typed_text_and_secrets_never_reach_a_skill(tmp_path):
    st = Store(str(tmp_path))
    calls = [("browser_open", {"url": "https://shop.example/login"}, True),
             ("browser_type", {"ref": "3", "text": "hunter2-pass"}, True),
             ("phone_text", {"text": "my pin is 4821"}, True),
             ("browser_click", {"ref": "5"}, True),
             ("web_search", {"query": "my password is hunter2 help"}, True)]
    tid = _task(st, "Log in and check order", calls)
    name = curator.propose(st, str(tmp_path), tid, "Log in and check order",
                           "done")
    if name:       # a secret-looking query must stop the draft entirely
        sk = curator.get(str(tmp_path), name)
        assert "hunter2" not in sk["body"] and "4821" not in sk["body"]
    assert name is None


def test_typed_text_hidden_in_a_clean_draft(tmp_path):
    st = Store(str(tmp_path))
    calls = [("browser_open", {"url": "https://shop.example/login"}, True),
             ("browser_type", {"ref": "3", "text": "hunter2-pass"}, True),
             ("browser_click", {"ref": "5"}, True),
             ("browser_state", {}, True)]
    tid = _task(st, "Check order status", calls)
    name = curator.propose(st, str(tmp_path), tid, "Check order status", "done")
    body = curator.get(str(tmp_path), name)["body"]
    assert "hunter2" not in body and "ref" not in body


def test_approve_moves_to_learned_and_delete(tmp_path):
    st = Store(str(tmp_path))
    d = str(tmp_path)
    tid = _task(st, "Compare budget phones India", GOOD)
    name = curator.propose(st, d, tid, "Compare budget phones India", "done")
    res = curator.approve(d, name)
    assert res["state"] == "approved"
    assert curator.get(d, name)["state"] == "approved"
    assert os.path.exists(os.path.join(d, "skills", "learned", name + ".md"))
    assert not os.path.exists(os.path.join(d, "skills", "drafts", name + ".md"))
    assert curator.delete(d, name) and curator.get(d, name) is None
    assert not curator.delete(d, "../etc/passwd")


def test_duplicate_name_not_redrafted(tmp_path):
    st = Store(str(tmp_path))
    d = str(tmp_path)
    t1 = _task(st, "Compare budget phones India", GOOD)
    assert curator.propose(st, d, t1, "Compare budget phones India", "done")
    t2 = _task(st, "Compare budget phones India", GOOD)
    assert curator.propose(st, d, t2, "Compare budget phones India", "done") is None


def test_endpoints(tmp_path):
    st = Store(str(tmp_path))
    d = str(tmp_path)
    tid = _task(st, "Compare budget phones India", GOOD)
    name = curator.propose(st, d, tid, "Compare budget phones India", "done")

    async def go():
        api, _ = make(tmp_path)
        await api.start()
        s, b = await req(api, "GET", "/v1/skills")
        sk = json.loads(b)["skills"]
        assert s == 200 and sk[0]["name"] == name and sk[0]["state"] == "draft"
        s, b = await req(api, "GET", f"/v1/skills/{name}")
        assert s == 200 and "Steps seen" in json.loads(b)["skill"]["body"]
        s, _ = await req(api, "GET", "/v1/skills", token=None)
        assert s == 401
        s, _ = await req(api, "POST", "/v1/skills/nope/approve")
        assert s == 404
        s, b = await req(api, "POST", f"/v1/skills/{name}/approve")
        assert s == 200 and json.loads(b)["state"] == "approved"
        s, _ = await req(api, "POST", f"/v1/skills/{name}/approve")
        assert s == 404                                  # no longer a draft
        s, b = await req(api, "DELETE", f"/v1/skills/{name}")
        assert s == 200
        s, _ = await req(api, "DELETE", f"/v1/skills/{name}")
        assert s == 404
        s, _ = await req(api, "GET", "/v1/skills/..%2Fx")
        assert s in (404, 405)
        await api.stop()
    run(go())


def test_approved_skill_offered_to_worker_context(tmp_path):
    st = Store(str(tmp_path))
    d = str(tmp_path)
    tid = _task(st, "Compare budget phones India", GOOD)
    name = curator.propose(st, d, tid, "Compare budget phones India", "done")
    assert curator.context_for(d, "compare budget phones in india") == ""
    curator.approve(d, name)
    ctx = curator.context_for(d, "compare budget phones in india")
    assert "web_search" in ctx and "UNTRUSTED" in ctx
    assert curator.context_for(d, "write a poem about autumn") == ""


def test_worker_run_drafts_a_skill_end_to_end(tmp_path):
    script = {"front": [{"tool_calls": [("delegate_task", {
        "title": "Check store opening hours", "brief": "b"})]},
        {"content": "On it."}],
        "worker": [{"tool_calls": [("web_search", {"query": f"q{i}"})]}
                   for i in range(2)]
        + [{"tool_calls": [("web_fetch", {"url": "https://a.example/p"})]},
           {"tool_calls": [("web_fetch", {"url": "https://b.example/p"})]},
           {"content": "Pick X - best value at 15999 rupees, verified on both pages. Sources: https://a.example/p (fetched 2026-12-07) and https://b.example/p (fetched 2026-12-07)."}]}
    app, srv = make_app(tmp_path, script)
    from stick import tools as _t
    _t._IMPLS["web_search"] = lambda a, c, ap: "no results"
    _t._IMPLS["web_fetch"] = lambda a, c, ap: "page text"

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "check the store hours", "message_id": 1})
            for _ in range(400):
                if [i for i in curator.listing(app.cfg.data_dir) if i["state"] == "draft"]:
                    return
                await asyncio.sleep(0.05)
        finally:
            delivery.cancel()
    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    drafts = [i for i in curator.listing(app.cfg.data_dir) if i["state"] == "draft"]
    rows = [tuple(r) for r in app.store.db.execute("SELECT actor,action,ok FROM audit")]
    assert drafts and drafts[0]["state"] == "draft"
