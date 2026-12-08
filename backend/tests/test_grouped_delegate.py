"""Benchmark B4: grouped delegate - sibling tasks on one goal with a
shared kv briefcase and sibling STATUS lines. Depth stays 1."""

import asyncio
import json
from types import SimpleNamespace

from solus import tools
from solus.agent import Solus
from solus.store import Store


def run(c):
    return asyncio.run(c)


def mk(tmp_path):
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    a.cfg = SimpleNamespace(providers=[SimpleNamespace(name="p1")])
    a._current_msg_id = 42
    a._cancelled_msgs = set()
    a._origin_task = {}
    a._task_msg = {}
    a._toolsets_set = lambda tid, ts: None
    a._task_model_set = lambda tid, m: None
    a.trace = lambda *args, **kw: None
    a._react_pick = lambda *args, **kw: None
    a._delegated_this_turn = False
    a._seen_this_turn = False
    a._dup_silence = False
    a.started = []
    a._start_worker = lambda tid, title, brief: a.started.append(
        (tid, title, brief))
    return a


def ctx_for(store, tid):
    ctx = tools.ToolContext(None, store)
    ctx.task_id = tid
    return ctx


GOAL = {"goal": "compare two APIs and ship one recommendation",
        "tasks": [
            {"title": "research provider A", "brief": "pricing and limits"},
            {"title": "research provider B", "brief": "pricing and limits",
             "model": "p1"}]}


def test_group_creates_siblings_with_roster(tmp_path):
    a = mk(tmp_path)
    out = json.loads(run(a._delegate_group(dict(GOAL))))
    assert out["state"] == "started" and out["group"] == "g1"
    ids = out["task_ids"]
    assert len(ids) == 2 and len(a.started) == 2
    # both rows carry the group, the roster names each sibling
    assert json.loads(a.store.kv_get("group:g1")) == ids
    for tid, title, brief in a.started:
        assert a.store.kv_get(f"task_group:{tid}") == "g1"
        assert GOAL["goal"] in brief
        for other in ids:
            assert f"#{other}" in brief
        assert "briefcase" in brief
    # the stored brief is the group brief (boot resume picks it up)
    assert "Siblings:" in a.store.task_get(ids[0])["brief"]
    # the origin dedupes a double-call
    again = run(a._delegate_group(dict(GOAL)))
    assert again.startswith("stop:")
    assert len(a.started) == 2


def test_group_validation(tmp_path):
    a = mk(tmp_path)
    assert "goal" in run(a._delegate_group({"tasks": [1, 2]}))
    one = dict(GOAL, tasks=GOAL["tasks"][:1])
    assert "2-6" in run(a._delegate_group(one))
    many = dict(GOAL, tasks=GOAL["tasks"] * 4)
    assert "2-6" in run(a._delegate_group(many))
    bad = dict(GOAL, tasks=[{"title": "x"}, {"title": "y", "brief": "z"}])
    assert "title and a brief" in run(a._delegate_group(bad))
    assert not a.started


def test_briefcase_shared_between_siblings(tmp_path):
    a = mk(tmp_path)
    ids = json.loads(run(a._delegate_group(dict(GOAL))))["task_ids"]
    ca, cb = ctx_for(a.store, ids[0]), ctx_for(a.store, ids[1])
    out = run(tools.run_tool("briefcase",
                             {"op": "set", "key": "api-a-price",
                              "value": "free tier 10 rpm"}, ca))
    assert out.startswith("set api-a-price")
    got = run(tools.run_tool("briefcase",
                             {"op": "get", "key": "api-a-price"}, cb))
    assert got.startswith("free tier 10 rpm")
    lst = run(tools.run_tool("briefcase", {"op": "list"}, cb))
    assert "api-a-price" in lst


def test_sibling_status_lines(tmp_path):
    a = mk(tmp_path)
    ids = json.loads(run(a._delegate_group(dict(GOAL))))["task_ids"]
    ca, cb = ctx_for(a.store, ids[0]), ctx_for(a.store, ids[1])
    run(tools.run_tool("briefcase",
                       {"op": "set", "key": "STATUS",
                        "value": "got the pricing page"}, ca))
    # every briefcase reply carries the siblings' STATUS lines
    out = run(tools.run_tool("briefcase", {"op": "list"}, cb))
    assert "siblings:" in out
    assert f"#{ids[0]}" in out and "got the pricing page" in out
    assert a.store.task_get(ids[0])["title"] in out
    # STATUS keys are namespaced: each worker's line is its own
    run(tools.run_tool("briefcase",
                       {"op": "set", "key": "STATUS",
                        "value": "still scraping"}, cb))
    out = run(tools.run_tool("briefcase", {"op": "list"}, ca))
    assert "still scraping" in out
    mine = run(tools.run_tool("briefcase",
                              {"op": "get", "key": "STATUS"}, ca))
    assert mine.startswith("got the pricing page")


def test_ungrouped_task_has_no_briefcase(tmp_path):
    st = Store(str(tmp_path))
    tid = st.task_create("lone", "b")
    ctx = ctx_for(st, tid)
    out = run(tools.run_tool("briefcase", {"op": "list"}, ctx))
    assert out.startswith("error: this task has no sibling group")


def test_depth_stays_one():
    worker_names = {t["function"]["name"] for t in tools.WORKER_TOOLS}
    front_names = {t["function"]["name"] for t in tools.FRONT_TOOLS}
    assert "delegate_group" in front_names
    assert "delegate_group" not in worker_names
    assert "delegate_task" not in worker_names
    assert "briefcase" in worker_names
