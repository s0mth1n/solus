"""Sub-agent API: list with live status, final report (summary, steps
with evidence, files, errors), cancel, retry from the last step."""

import asyncio
import json
import time
from types import SimpleNamespace

from stick.agent import Stick
from stick.appapi import AppAPI
from stick.plan import Plan
from stick.store import Store


def run(c):
    return asyncio.run(c)


def mk(tmp_path):
    a = object.__new__(Stick)
    a.store = Store(str(tmp_path))
    a.cfg = SimpleNamespace(timezone="UTC", worker_process_mode="off",
                               worker_timeout=600)
    a.workers = {}
    a._waiting = set()
    a._progress = {}
    a.trace = lambda *args, **kw: None
    a.emitted = []
    a._emit_app = lambda t, **kw: a.emitted.append((t, kw))
    a.reacted = []
    a._react_stopped = lambda origin: a.reacted.append(origin)
    a._origin = lambda tid: None
    a.started = []
    a._start_worker = lambda tid, title, brief: a.started.append(
        (tid, title, brief))
    # the worker asks the memory guard before it starts a job and notes when
    # one finishes; a stand-in without it crashed every worker test with
    # AttributeError instead of exercising the cap (12-16)
    a.memguard = SimpleNamespace(allows=lambda what: (True, ""),
                                 note_finished=lambda what: None)
    return a


def call(name, **args):
    return {"name": name, "arguments": json.dumps(args)}


# ---- store ----

def test_events_are_capped_per_task_and_ordered(tmp_path):
    st = Store(str(tmp_path))
    tid = st.task_create("t", "b")
    other = st.task_create("o", "b")
    for i in range(st.EVENT_CAP + 30):
        st.task_event_add(tid, "tool", "web_fetch", True, f"call {i}")
    st.task_event_add(other, "tool", "shell", True, "x")
    evs = st.task_events(tid, 1000)
    assert len(evs) == st.EVENT_CAP
    assert evs[0]["detail"] == "call 30" and evs[-1]["detail"] == "call 229"
    assert len(st.task_events(other)) == 1


def test_reopen_only_a_finished_task(tmp_path):
    """A DONE TASK IS FINISHED TOO (row 35, 12-17): the answer that came back
    thin is the one a person most often wants again, so it is reopenable. A
    running task is not, and an id that is not a task is not."""
    st = Store(str(tmp_path))
    ids = {s: st.task_create(s, "b") for s in ("done", "failed", "running")}
    st.task_finish(ids["done"], "done", "ok", [])
    st.task_finish(ids["failed"], "failed", "boom", [])
    assert st.task_reopen(ids["done"])
    assert not st.task_reopen(ids["running"])
    assert st.task_reopen(ids["failed"])
    row = st.task_full(ids["failed"])
    assert row["status"] == "running" and row["finished"] is None


# ---- events from tool calls ----

def test_tool_calls_record_events_files_and_errors(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    a._trace_tool(call("web_fetch", url="https://x.example"), "page text",
                  True, tid)
    a._trace_tool(call("write_file", path="notes.txt", content="x"),
                  "wrote notes.txt", True, tid)
    a._trace_tool(call("shell", command="false"), "error: exit 1", False,
                  tid)
    evs = a.store.task_events(tid)
    kinds = [(e["kind"], e["name"]) for e in evs]
    assert ("tool", "web_fetch") in kinds
    assert ("file", "write_file") in kinds
    assert ("error", "shell") in kinds
    assert [e["detail"] for e in evs if e["kind"] == "file"] == ["notes.txt"]
    assert a.store.task_event_count(tid) == 3


def test_typed_text_never_lands_in_events(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    a._trace_tool(call("browser_type", text="hunter2-password"),
                  "typed", True, tid)
    blob = json.dumps(a.store.task_events(tid))
    assert "hunter2" not in blob


# ---- plan, report ----

def test_report_has_steps_with_evidence_files_and_errors(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("compare phones", "the brief")
    plan = Plan("this task", ["search", "fetch pages", "write pdf"])
    a._plan_save(tid, plan, [], True)
    a._trace_tool(call("web_search", query="q"), "results", True, tid)
    a._trace_tool(call("web_fetch", url="https://x.example"), "page",
                  True, tid)
    plan.mark(0, Plan.DONE)
    a._plan_save(tid, plan, [1], False)
    a._trace_tool(call("pdf", title="t"), "built /data/out.pdf", True, tid)
    a._trace_tool(call("web_fetch", url="https://y.example"),
                  "error: timeout", False, tid)
    a.store.task_finish(tid, "failed", "ran out of time", ["/data/out.pdf"])
    rep = a._subagent_report(tid)
    assert rep["status"] == "failed" and rep["retryable"]
    assert not rep["cancellable"]
    assert rep["steps_done"] == 1 and rep["steps_total"] == 3
    first = rep["steps"][0]
    assert first["status"] == "done"
    assert [e["tool"] for e in first["recent_calls"]] == ["web_search",
                                                          "web_fetch"]
    assert first["evidence"] == []      # no file made in that window
    assert rep["steps"][1]["recent_calls"] == []
    # each entry carries its own path and whether the file is still there
    # (12-16): the report used to name a file the same way whether it existed
    # or not, and the app listed one whose tap 404'd
    named = [f for f in rep["files"] if f["path"] == "/data/out.pdf"]
    assert named and named[0]["gone"] is True, rep["files"]
    assert any("timeout" in e["detail"] for e in rep["errors"])
    assert any(e["tool"] == "task" and "ran out of time" in e["detail"]
               for e in rep["errors"])
    assert rep["summary"] == "ran out of time"
    assert rep["brief"] == "the brief"


def test_a_later_plan_tick_keeps_earlier_evidence(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    plan = Plan("g", ["one", "two"])
    a._plan_save(tid, plan, [], True)
    a._trace_tool(call("web_search", query="q"), "r", True, tid)
    plan.mark(0, Plan.DONE)
    a._plan_save(tid, plan, [1], False)
    time.sleep(0.01)
    a._trace_tool(call("web_fetch", url="u"), "r", True, tid)
    plan.mark(1, Plan.DONE)
    a._plan_save(tid, plan, [2], False)
    steps = a._plan_get(tid)["steps"]
    assert [e["tool"] for e in steps[0]["recent_calls"]] == ["web_search"]
    assert [e["tool"] for e in steps[1]["recent_calls"]] == ["web_fetch"]


# ---- live status ----

def test_list_shows_live_state_and_finished_summary(tmp_path):
    a = mk(tmp_path)
    live = a.store.task_create("live", "b")
    queued = a.store.task_create("queued", "b")
    lost = a.store.task_create("lost", "b")
    fin = a.store.task_create("fin", "b")
    a.store.task_finish(fin, "done", "all finished here", [])

    async def go():
        async def forever():
            await asyncio.sleep(30)
        a.workers[live] = asyncio.create_task(forever())
        a.workers[queued] = asyncio.create_task(forever())
        a._waiting.add(queued)
        a._trace_tool(call("web_fetch", url="u"), "r", True, live)
        plan = Plan("g", ["step a", "step b"])
        a._plan_save(live, plan, [], True)
        out = await a._subagent_control("subagents:" + json.dumps({}))
        for w in a.workers.values():
            w.cancel()
        return out
    rows = {r["id"]: r for r in run(go())["subagents"]}
    assert rows[live]["state"] == "running"
    assert rows[live]["last_tool"] == "web_fetch"
    assert rows[live]["current_step"] == "step a"
    assert rows[live]["steps_total"] == 2 and rows[live]["tool_calls"] == 1
    assert rows[queued]["state"] == "queued"
    assert rows[lost]["state"] == "orphaned"
    assert rows[fin]["summary"] == "all finished here"
    assert "state" not in rows[fin]
    only = run(a._subagent_control("subagents:" + json.dumps(
        {"status": "finished"})))["subagents"]
    assert [r["id"] for r in only] == [fin]


# ---- cancel ----

def test_cancel_running_worker_and_refuse_others(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    fin = a.store.task_create("f", "b")
    a.store.task_finish(fin, "done", "ok", [])

    async def go():
        async def forever():
            await asyncio.sleep(30)
        w = asyncio.create_task(forever())
        a.workers[tid] = w
        out = a.subagent_cancel(tid)
        await asyncio.sleep(0)
        return out, w
    out, w = run(go())
    assert out == {"ok": True, "id": tid, "status": "cancelled"}
    assert a.store.task_full(tid)["status"] == "cancelled"
    assert a.reacted == [None] and ("task_status", {
        "id": tid, "status": "cancelled"}) in a.emitted
    assert not a.subagent_cancel(fin)["ok"]
    assert a.subagent_cancel(999)["error"] == "no such task"


# ---- retry ----

def test_retry_continues_from_the_last_finished_step(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("compare phones", "the original brief")
    plan = Plan("g", ["search", "fetch", "write"])
    a._plan_save(tid, plan, [], True)
    a._trace_tool(call("web_search", query="q"), "r", True, tid)
    plan.mark(0, Plan.DONE)
    a._plan_save(tid, plan, [1], False)
    a._trace_tool(call("write_file", path="draft.txt", content="x"), "ok",
                  True, tid)
    a.store.task_finish(tid, "failed", "ran out of time", [])
    out = a.subagent_retry(tid)
    assert out == {"ok": True, "id": tid, "status": "running"}
    assert a.store.task_full(tid)["status"] == "running"
    (started_id, title, brief), = a.started
    assert started_id == tid and title == "compare phones"
    assert brief.startswith("the original brief")
    assert "RETRY" in brief and "search" in brief and "web_search" in brief
    assert "Continue from: fetch" in brief and "draft.txt" in brief
    # the stored brief is untouched, so retrying twice never stacks notes
    assert a.store.task_full(tid)["brief"] == "the original brief"


def test_retry_refuses_running_and_unknown_but_not_done(tmp_path):
    """Row 35, 12-17: a finished task is the one a person retries most, so
    the refusal is for a task that is still running and for an id that is not
    a task - not for one that finished."""
    a = mk(tmp_path)
    running = a.store.task_create("r", "b")
    done = a.store.task_create("d", "b")
    a.store.task_finish(done, "done", "ok", [])
    assert "not retryable" in a.subagent_retry(running)["error"]
    assert a.subagent_retry(404)["error"] == "no such task"
    assert a.subagent_retry(done)["ok"] is True
    assert [row[0] for row in a.started] == [done]


def test_retry_refuses_while_a_worker_is_still_winding_down(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    a.store.task_finish(tid, "cancelled", "stopped by owner", [])

    async def go():
        async def forever():
            await asyncio.sleep(30)
        a.workers[tid] = asyncio.create_task(forever())
        out = a.subagent_retry(tid)
        a.workers[tid].cancel()
        return out
    out = run(go())
    assert not out["ok"] and "still running" in out["error"]
    assert a.store.task_full(tid)["status"] == "cancelled"


# ---- HTTP ----

async def req(api, method, path, body=None):
    r, w = await asyncio.open_connection("127.0.0.1", api.port)
    data = json.dumps(body).encode() if body is not None else b""
    w.write((f"{method} {path} HTTP/1.1\r\nHost: x\r\n"
             f"Authorization: Bearer tok\r\n"
             f"Content-Length: {len(data)}\r\n\r\n").encode() + data)
    await w.drain()
    resp = await r.read()
    w.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(payload or b"{}")


def test_subagent_http_end_to_end(tmp_path):
    async def go():
        a = mk(tmp_path)
        run_id = a.store.task_create("running one", "b")
        failed = a.store.task_create("failed one", "brief text")
        a.store.task_finish(failed, "failed", "network down", [])

        async def forever():
            await asyncio.sleep(30)
        a.workers[run_id] = asyncio.create_task(forever())
        api = AppAPI(Store(str(tmp_path)), str(tmp_path),
                     lambda item: None, token="tok", port=0,
                     on_control=a._app_control)
        await api.start()
        s, b = await req(api, "GET", "/v1/subagents")
        assert s == 200 and {r["id"] for r in b["subagents"]} == {
            run_id, failed}
        s, b = await req(api, "GET", "/v1/subagents?status=running")
        assert [r["id"] for r in b["subagents"]] == [run_id]
        s, b = await req(api, "GET", "/v1/subagents?status=weird")
        assert s == 400
        s, b = await req(api, "GET", f"/v1/subagents/{failed}")
        assert s == 200 and b["subagent"]["retryable"]
        assert b["subagent"]["errors"][0]["detail"] == "network down"
        s, b = await req(api, "GET", "/v1/subagents/999")
        assert s == 404
        s, b = await req(api, "GET", "/v1/subagents/abc")
        assert s == 400
        s, b = await req(api, "POST", f"/v1/subagents/{failed}/cancel")
        assert s == 409                       # not running
        s, b = await req(api, "POST", f"/v1/subagents/{run_id}/retry")
        assert s == 409                       # not retryable
        s, b = await req(api, "POST", f"/v1/subagents/{failed}/retry")
        assert s == 200 and b["status"] == "running"
        s, b = await req(api, "POST", f"/v1/subagents/{run_id}/cancel")
        assert s == 200 and b["status"] == "cancelled"
        s, b = await req(api, "GET", f"/v1/subagents/{run_id}")
        assert b["subagent"]["status"] == "cancelled"
        s, b = await req(api, "POST", f"/v1/subagents/{run_id}")
        assert s == 405
        s, b = await req(api, "POST", f"/v1/subagents/{run_id}/explode")
        assert s == 404
        for w in a.workers.values():
            w.cancel()
        await api.stop()
    run(go())


# ---- reviewer Q-27..Q-32 ----

def test_masked_tools_leave_only_a_fixed_summary(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    a._trace_tool(call("browser_press", key="hunter2pw"), "pressed", True, tid)
    a._trace_tool(call("phone_mcp", tool="x", args={"p": "s3cretvalue"}),
                  "ok", True, tid)
    a._trace_tool(call("browser_fill", text="pw123456"), "filled pw123456",
                  True, tid)
    a._trace_tool(call("browser_state"), "field value: pw123456", True, tid)
    blob = json.dumps(a.store.task_events(tid))
    for bad in ("hunter2pw", "s3cretvalue", "pw123456"):
        assert bad not in blob


def test_evidence_only_for_files_calls_are_recent_calls(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    plan = Plan("g", ["one", "two"])
    a._plan_save(tid, plan, [], True)
    a._trace_tool(call("web_search", query="q"), "r", True, tid)
    a._trace_tool(call("write_file", path="a.txt", content="x"), "ok", True,
                  tid)
    plan.mark(0, Plan.DONE)
    a._plan_save(tid, plan, [1], False)
    st = a._plan_get(tid)["steps"][0]
    assert [e["detail"] for e in st["evidence"]] == ["a.txt"]
    assert len(st["recent_calls"]) == 2


def test_retry_brief_says_claimed_done_verify(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    plan = Plan("g", ["one", "two"])
    a._plan_save(tid, plan, [], True)
    plan.mark(0, Plan.DONE)
    a._plan_save(tid, plan, [1], False)
    assert "claimed" in a._resume_brief(tid, "b") and \
        "verify" in a._resume_brief(tid, "b")


def test_report_body_is_redacted(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "key nvapi-AbCdEfGh123456789xYz here")
    a.store.task_finish(tid, "done", "api_key=nvapi-AbCdEfGh123456789xYz",
                        [])
    assert "AbCdEfGh123456789" not in json.dumps(a._subagent_report(tid))


def test_events_batch_in_one_commit_and_flush(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")

    async def go():
        for i in range(10):
            a._record_task_event(tid, "web_fetch", "u", "r", True, {})
        assert a.store.task_event_count(tid) == 0     # buffered
        a._flush_task_events()
    run(go())
    assert a.store.task_event_count(tid) == 10


def test_old_plans_are_pruned_with_their_events(tmp_path):
    st = Store(str(tmp_path))
    gone = st.task_create("g", "b")
    st.task_finish(gone, "done", "x", [])
    kept = st.task_create("k", "b")
    st.kv_set(f"task_plan:{gone}", "{}")
    st.kv_set(f"task_plan:{kept}", "{}")
    st.task_plans_prune({str(kept)})
    assert st.kv_get(f"task_plan:{gone}") is None
    assert st.kv_get(f"task_plan:{kept}") == "{}"


def test_retry_keeps_the_origin_message(tmp_path):
    a = mk(tmp_path)
    a._task_msg = {}
    tid = a.store.task_create("t", "b", origin_msg=77) \
        if "origin_msg" in Store.task_create.__code__.co_varnames \
        else a.store.task_create("t", "b")
    a.store.task_finish(tid, "failed", "x", [])
    a.store.task_origin = lambda t: 77
    a.subagent_retry(tid)
    assert a._task_msg[tid] == 77


def test_interrupted_task_is_retryable(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    a.store.db.execute("UPDATE tasks SET status='interrupted' WHERE id=?",
                       (tid,))
    a.store.db.commit()
    assert a._subagent_report(tid)["retryable"] is True
    assert a.subagent_retry(tid)["ok"] is True
    assert a.store.task_full(tid)["status"] == "running"


def test_worker_does_not_overwrite_a_cancelled_row(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")
    a.store.task_finish(tid, "cancelled", "stopped by owner", [])
    cur = a.store.task_get(tid)
    assert cur["status"] == "cancelled"
    import inspect
    src = inspect.getsource(Stick._worker_run)
    assert "task_finish_skipped_cancelled" in src


def test_cancelled_row_stays_cancelled_after_worker_timeout(tmp_path):
    a = mk(tmp_path)
    a.cfg = SimpleNamespace(timezone="UTC", worker_process_mode="off",
                               worker_timeout=0.2)
    a.semaphore = asyncio.Semaphore(2)
    a._worker_started = set()
    a.phone = None
    a.results = asyncio.Queue()
    a._toolsets_set = lambda *x: None
    a._toolsets_rt_clear = lambda *x: None
    a._reduced_set = lambda *x: None
    tid = a.store.task_create("t", "b")

    async def slow(task_id, title, brief):
        a.store.task_finish(task_id, "cancelled", "stopped by owner", [])
        await asyncio.sleep(30)
    a._worker_run = slow

    async def go():
        await a._worker(tid, "t", "b")
    run(go())
    row = a.store.task_full(tid)
    assert row["status"] == "cancelled" and row["result"] == "stopped by owner"
    assert a.results.empty()


def _timeout_agent(tmp_path):
    a = mk(tmp_path)
    a.cfg = SimpleNamespace(timezone="UTC", worker_process_mode="off",
                               worker_timeout=1)
    a.semaphore = asyncio.Semaphore(1)
    a._worker_started = set()
    a.phone = None
    a.results = asyncio.Queue()
    a._toolsets_set = lambda *x: None
    a._toolsets_rt_clear = lambda *x: None
    a._reduced_set = lambda *x: None
    a.pending_approvals = {}
    a.edits = []

    class TG:
        async def send(self, text, reply_to=None, buttons=None):
            return 5

        async def edit_message(self, mid, text, **kw):
            a.edits.append(text)
    a.tg = TG()
    return a


def test_timeout_fails_with_partial_result_and_cleans_up(tmp_path):
    a = _timeout_agent(tmp_path)
    tid = a.store.task_create("t", "b")

    async def stub(task_id, title, brief):
        a._trace_tool(call("web_fetch", url="u"), "r", True, task_id)
        await a._ask_approval(task_id, "git push", "")     # never answered
    a._worker_run = stub

    async def go():
        await a._worker(tid, "t", "b")
        # the semaphore was released: another worker can take it
        await asyncio.wait_for(a.semaphore.acquire(), 0.5)
    run(go())
    row = a.store.task_full(tid)
    assert row["status"] == "failed"
    assert "ran out of time" in row["result"] and "web_fetch" in row["result"]
    assert a.pending_approvals == {}
    assert ("task_status", {"id": tid, "status": "failed"}) in a.emitted
    assert any(t == "approval_resolved" for t, _ in a.emitted)


def test_cancelled_stays_cancelled_through_timeout_with_pending_approval(
        tmp_path):
    a = _timeout_agent(tmp_path)
    tid = a.store.task_create("t", "b")

    async def stub(task_id, title, brief):
        a.store.task_finish(task_id, "cancelled", "stopped by owner", [])
        await a._ask_approval(task_id, "git push", "")
    a._worker_run = stub
    run(a._worker(tid, "t", "b"))
    row = a.store.task_full(tid)
    assert row["status"] == "cancelled" and row["result"] == "stopped by owner"
    assert a.pending_approvals == {} and a.results.empty()


def test_cancel_while_card_is_sending_frees_the_slot(tmp_path):
    a = _timeout_agent(tmp_path)

    class SlowTG:
        async def send(self, text, reply_to=None, buttons=None):
            await asyncio.sleep(30)

        async def edit_message(self, mid, text, **kw):
            pass
    a.tg = SlowTG()

    async def go():
        t = asyncio.create_task(a._ask_request("schedule: x"))
        await asyncio.sleep(0.05)
        assert len(a.pending_approvals) == 1
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    run(go())
    assert a.pending_approvals == {}
    assert any(t == "approval_resolved" for t, _ in a.emitted)


def test_flush_waits_for_an_in_flight_drain_and_keeps_order(tmp_path):
    a = mk(tmp_path)
    tid = a.store.task_create("t", "b")

    async def go():
        for i in range(30):                  # crosses the 25-row batch
            a._record_task_event(tid, f"t{i}", "", "", True, {})
        a._flush_task_events()               # drain may still be queued
        names = [e["name"] for e in a.store.task_events(tid, 100)]
        assert names == [f"t{i}" for i in range(30)]
        await asyncio.sleep(0.1)             # the drain task finds nothing
        assert a.store.task_event_count(tid) == 30
    run(go())


def test_a_short_duration_is_not_rounded_down_to_zero():
    """The same rounding that said "0-minute cap" for a one-second cap: a
    duration under a minute is named in seconds, never as "0 min"."""
    from stick.agent import _ago
    assert _ago(1) == "1s", _ago(1)
    assert _ago(30) == "30s", _ago(30)
    assert _ago(90) == "1 min", _ago(90)
    assert _ago(3700) == "1 h", _ago(3700)
    assert "0 " not in _ago(59), _ago(59)
