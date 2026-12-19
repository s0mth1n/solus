"""Regression tests for failures found on the phone: bare-name file_done,
worker report as reply, silent worker after its last tool, false secret
refusal, retry after a failed page load, research ends with sources and
numbers."""
import asyncio
import types
import os
import re

from solus import browser
from solus import tools as T
from tests.test_core import make_app, run, ordered_workers  # noqa: F401


async def _until(pred, n=400):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def _record(app):
    app.replies = []
    orig = app.tg.send

    async def send(text, reply_to=None, buttons=None):
        app.replies.append((text, reply_to))
        return await orig(text, reply_to=reply_to, buttons=buttons)
    app.tg.send = send


def _with_browser(app):
    """Register the browser the way Solus.__init__ does when
    services.browser is on, so this turn's schema carries browser_open.

    THE DOOR JUDGES A FAMILY NAME BY THE SCHEMA (12-17, f04d3e97): a browser_
    name the turn was not offered is refused as "not one of the tools this
    turn was given", and the offer carries those names only on a page turn,
    which needs app.browser_tools. Stubbing app.browser_run alone left the
    name out of the schema, so the fixtures below were reading the hole
    rather than the gate they are about. Call this BEFORE stubbing
    app.browser_run - register sets that attribute itself.
    """
    browser.register(app)
    app._extra_tools += app.browser_tools


def _finished(app):
    t = app.store.tasks()
    return bool(t) and t[0]["status"] != "running"


def _delegate_script(title, brief, worker):
    return {"front": [
        {"tool_calls": [("delegate_task", {"title": title, "brief": brief})]},
        {"content": "On it."}], "worker": worker}


# 1. file_done with a bare file name
def test_file_done_accepts_bare_name_of_file_in_out_dir(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = T.ToolContext(app.cfg, app.store)
    out = ctx.data_path("out")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "notes.txt"), "w") as f:
        f.write("hello")
    res = T._file_done({"path": "notes.txt"}, ctx, app)
    assert not res.startswith("error"), res
    assert [os.path.basename(p) for p in ctx.files] == ["notes.txt"]
    srv.stop()


def test_file_done_bare_name_of_file_made_by_shell_is_delivered(tmp_path):
    script = _delegate_script("make notes", "write notes to a text file", [
        {"tool_calls": [("shell", {"command": "echo hi > notes.txt"})]},
        {"tool_calls": [("file_done", {"path": "notes.txt"})]},
        {"content": "Notes are in the file."}])
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "write notes to a text file", "message_id": 1})
            assert await _until(lambda: any(k == "doc" for k, _ in app.tg.sent))
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    assert any(p.endswith("notes.txt") for k, p in app.tg.sent if k == "doc")
    srv.stop()


# 2. the worker's report becomes the reply
def test_worker_report_is_the_reply_to_the_owner_message(tmp_path):
    script = _delegate_script("check ports", "which port does ssh use", [
        {"content": "SSH listens on port 22 on this box."}])
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "which port does ssh use here", "message_id": 5})
            assert await _until(lambda: any("22" in t for t, _ in app.replies))
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    hit = [(t, r) for t, r in app.replies if "22" in t]
    assert hit and hit[0][1] == 5, app.replies
    srv.stop()


# 3. worker silent after its last tool is forced to finish
def test_worker_silent_after_last_tool_is_forced_to_finish(tmp_path):
    script = _delegate_script("disk check", "how much disk is free", [
        {"tool_calls": [("shell", {"command": "echo 42G free"})]},
        {"content": ""},                     # silent after the tool
        {"content": ""},
        {"content": "About 42G of disk is free."}])
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "how much disk is free", "message_id": 6})
            assert await _until(lambda: _finished(app))
            await asyncio.sleep(0.5)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    assert app.store.tasks()[0]["status"] == "done", app.replies
    assert any("42" in t for t, _ in app.replies), app.replies
    srv.stop()


# 4. false secret refusal
def test_benign_notes_are_not_refused_as_secrets():
    benign = [
        "Owner likes to spin up a Pi on weekends",
        "Owner's pincode area is Pune 411001",
        "Owner has a Samsung A34 with 128 GB storage",
        "The otp screen on the bank app is slow",
        "Birthday is 3 July 2007",
        "Wi-Fi plan is 100 Mbps from Airtel",
        "Prefers the telegram bot over the app",
        "Order total was 12999 rupees",
        "Phone number format is +91 90000 00001 for contacts",
        "Keeps a secret santa list every December",
        "Typical bedtime is 11:30, wakes at 7:00",
        "Uses password manager Bitwarden",
    ]
    wrong = [t for t in benign if T.looks_secret(t)]
    assert not wrong, f"false secret refusals: {wrong}"


def test_real_secrets_still_refused():
    for t in ["my password is hunter22", "api_key = sk-abcdefghijklmnopqrstuv",
              "card 4111 1111 1111 1111", "nvapi-abcdefghijklmnop1234"]:
        assert T.looks_secret(t), t


# 5. retry after a failed page load
def test_a_turn_whose_only_page_load_failed_does_not_report_a_title(tmp_path):
    """Every page load in the turn failed, so an answer about the page is a
    claim with no receipt. The front turn now refuses it and says what it
    tried, instead of passing on "The page title is Example Domain." after
    "error: page load failed: timeout" (the worker path already did this at
    the worker path's load_failed_gate in _worker_run; the front path did not)."""
    script = {"front": [
        {"tool_calls": [("browser_open", {"url": "https://example.com"})]},
        {"content": "The page title is Example Domain."}], "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    _record(app)
    _with_browser(app)
    calls = []

    async def fake(name, args, out_dir="."):
        calls.append(name)
        return "error: page load failed: timeout"
    app.browser_run = fake

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "click the login button on example.com and tell me the title",
                              "message_id": 7})
            assert await _until(lambda: bool(app.replies))
            await asyncio.sleep(0.3)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    said = " ".join(t for t, _ in app.replies)
    assert calls == ["browser_open"], calls
    assert "Example Domain" not in said, f"a title it never read: {said}"
    # and it says what it tried and why, rather than only refusing
    assert "example.com" in said and "timed out" in said, said
    srv.stop()


def test_one_failed_load_then_a_good_one_still_answers(tmp_path):
    """The gate is about every load failing, not any load failing: a turn
    that failed once and then read the page answers normally."""
    # two DIFFERENT urls on purpose: an identical second call is caught as a
    # repeat (plan.py:39) and would leave by the forced-final exit, which is a
    # different path. This one has to reach the normal return to test the gate.
    script = {"front": [
        {"tool_calls": [("browser_open", {"url": "https://example.com"})]},
        {"tool_calls": [("browser_open", {"url": "https://example.org"})]},
        {"content": "The page title is Example Domain."}], "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    _record(app)
    _with_browser(app)
    calls = []

    async def fake(name, args, out_dir="."):
        calls.append(name)
        if len(calls) == 1:
            return "error: page load failed: timeout"
        return "ok title: Example Domain"
    app.browser_run = fake

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "click the login button on example.com and tell me the title",
                              "message_id": 7})
            assert await _until(lambda: bool(app.replies))
            await asyncio.sleep(0.3)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    said = " ".join(t for t, _ in app.replies)
    assert "Example Domain" in said, f"a good load was refused: {said}"
    srv.stop()


def test_the_forced_final_exit_does_not_report_a_title_either(tmp_path):
    """The second door. A repeated identical failed call leaves by the
    repeat break into _front_forced_final, which asks the model to answer
    with no page-load check of its own, so the gate has to cover that exit
    too or the same claim ships one step further along."""
    script = {"front": [
        {"tool_calls": [("browser_open", {"url": "https://example.com"})]},
        {"tool_calls": [("browser_open", {"url": "https://example.com"})]},
        {"content": "The page title is Example Domain."}], "worker": []}
    app, srv = make_app(tmp_path, script)
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    _record(app)
    _with_browser(app)

    async def fake(name, args, out_dir="."):
        return "error: page load failed: timeout"
    app.browser_run = fake

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "click the login button on example.com and tell me the title",
                              "message_id": 7})
            assert await _until(lambda: bool(app.replies))
            await asyncio.sleep(0.3)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    said = " ".join(t for t, _ in app.replies)
    assert "Example Domain" not in said, f"the forced exit shipped it: {said}"
    srv.stop()


def test_a_worker_is_refused_the_browser_tool():
    """The other half of the same contract: page work belongs to the main
    run, so a worker that tries browser_open is refused by the tool gate
    rather than running it (the tool_allowed refusal in the worker branch of _front_tool)."""
    from solus import tools as TL
    worker = types.SimpleNamespace(offered={"delegate_task"}, enabled_toolsets=None)
    assert TL.tool_allowed("browser_open", worker) is False
    main = types.SimpleNamespace(offered=None, enabled_toolsets=None)
    assert TL.tool_allowed("browser_open", main) is True


# 6. research ends with named sources and numbers
def test_research_task_ends_with_named_source_and_numbers(tmp_path):
    script = _delegate_script(
        "Research budget phones", "research the best phones under 15000 rupees, prices", [
            {"content": "Several phones are decent value right now."},
            {"content": "Several phones are decent value right now."},
            {"content": ("Pick Redmi 13 5G at Rs 12,999 on Amazon.in (checked 5 Dec 2026), "
                         "against Poco M6 at Rs 11,499 on Flipkart. Redmi has the better "
                         "screen, 120 Hz.")}])
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "research the best phones under 15000 rupees",
                              "message_id": 8})
            assert await _until(lambda: any(
                r == 8 and "Several" not in t and len(t) > 20
                for t, r in app.replies) or _finished(app), 400)
            await asyncio.sleep(1)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 90))
    final = " ".join(t for t, _ in app.replies)
    assert "Several phones are decent" not in final, app.replies
    assert re.search(r"Amazon|Flipkart", final) and re.search(r"\d{2},?\d{3}", final)
    srv.stop()


def test_page_load_retry_answer_reaches_the_owner(tmp_path):
    script = _delegate_script("open page", "open example.com and tell me the title", [
        {"content": "The page title is Example Domain."}])
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "open example.com and tell me the title",
                              "message_id": 7})
            assert await _until(lambda: _finished(app))
            await asyncio.sleep(0.5)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    assert any("Example Domain" in t for t, _ in app.replies), app.replies
    srv.stop()


# 8. a legit phone flow is not cut by the repeat or step caps
def _phone_flow(n_pairs):
    steps = []
    for i in range(n_pairs):
        steps.append({"tool_calls": [("phone_tree", {})]})      # same args each time
        steps.append({"tool_calls": [("phone_tap", {"ref": str(i)})]})
    steps.append({"content": "Opened the chat and the To field is focused."})
    return steps


def _phone_app(tmp_path, pairs):
    script = _delegate_script(
        "open new chat", "use the phone_tree tool to open Messages and start a chat",
        _phone_flow(pairs))
    app, srv = make_app(tmp_path, script)
    _record(app)
    calls = []

    async def fake_tool(call, ctx, task_id):
        calls.append(call["function"]["name"])
        return "ok: screen read" if call["function"]["name"] == "phone_tree" \
            else "ok: tapped"
    app._worker_tool = fake_tool
    return app, srv, calls


def test_phone_flow_repeating_phone_tree_after_taps_is_not_cut(tmp_path):
    app, srv, calls = _phone_app(tmp_path, 8)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "open a new chat in Messages", "message_id": 1})
            assert await _until(lambda: _finished(app))
        finally:
            d.cancel()
    run(go())
    t = app.store.tasks()[0]
    assert t["status"] == "done", (t["status"], t["result"])
    assert calls.count("phone_tree") == 8
    srv.stop()


def test_phone_flow_gets_a_higher_step_cap_than_chat_tasks(tmp_path):
    app, srv, calls = _phone_app(tmp_path, 20)    # 40 tool steps > chat cap of 25

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "open a new chat in Messages", "message_id": 1})
            assert await _until(lambda: _finished(app), 800)
        finally:
            d.cancel()
    run(go())
    t = app.store.tasks()[0]
    assert t["status"] == "done", (t["status"], t["result"])
    srv.stop()


def test_forced_stop_states_the_reason_and_step(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = T.ToolContext(app.cfg, app.store)
    status, text = run(app._forced_final([], ctx, "steps", 7, steps=25,
                                         cap=25, last_tool="phone_tap"))
    assert status == "failed"
    assert "25-step cap" in text and "phone_tap" in text, text
    srv.stop()


# 9. plan_update cannot mark steps done without work, and a stalled model
#    ends the task with an honest failure
def test_plan_update_done_needs_a_real_action_first(tmp_path):
    import json
    app, srv = make_app(tmp_path, [])
    ctx = T.ToolContext(app.cfg, app.store)
    ctx.on_phone = True

    def call(args):
        return {"id": "1", "function": {"name": "plan_update",
                                        "arguments": json.dumps(args)}}
    out = run(app._worker_tool_inner(call({"steps": ["open chat", "type", "send"]}), ctx, 1))
    assert "1." in out or "open chat" in out
    out = run(app._worker_tool_inner(call({"done": [1, 2, 3]}), ctx, 1))
    assert out.startswith("error: those steps are not done yet"), out
    ctx.actions_since_plan = 1                      # one tap happened
    out = run(app._worker_tool_inner(call({"done": [1, 2, 3]}), ctx, 1))
    assert out.startswith("error"), "one action cannot finish three steps"
    out = run(app._worker_tool_inner(call({"done": [1]}), ctx, 1))
    assert not out.startswith("error"), out
    srv.stop()


def test_stalled_model_ends_the_task_failed_with_a_reason(tmp_path):
    script = _delegate_script("open chat", "use the phone_tree tool to open a chat",
                              [{"content": "never used"}])
    app, srv = make_app(tmp_path, script)
    _record(app)
    app.worker_stall = 0.3
    orig = app._chat

    async def slow(msgs, *a, **k):
        if k.get("tools") is not None and any(
                t["function"]["name"] == "plan_update" for t in k["tools"]):
            await asyncio.sleep(5)
        return await orig(msgs, *a, **k)
    app._chat = slow

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "open a chat in Messages", "message_id": 1})
            assert await _until(lambda: _finished(app), 200)
        finally:
            d.cancel()
    run(go())
    t = app.store.db.execute(
        "SELECT status, result FROM tasks ORDER BY id LIMIT 1").fetchone()
    assert t["status"] == "failed", (t["status"], t["result"])
    assert "no model answer" in (t["result"] or ""), t["result"]
    srv.stop()


def test_file_done_ends_a_one_file_task(tmp_path):
    """After file_done on a one-file ask the task is over: the model's
    next tool call (an unrequested story file) never runs."""
    script = _delegate_script("make notes", "make notes.txt with the word world", [
        {"tool_calls": [("shell", {"command": "echo world > notes.txt"})]},
        {"tool_calls": [("file_done", {"path": "notes.txt"})]},
        {"tool_calls": [("write_file", {"path": "story.txt", "content": "Mara"})]},
        {"content": "notes.txt has the word world."}])
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "make notes.txt with the word world", "message_id": 1})
            assert await _until(lambda: any(k == "doc" for k, _ in app.tg.sent))
            await asyncio.sleep(0.3)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    docs = [p for k, p in app.tg.sent if k == "doc"]
    assert docs and all(p.endswith("notes.txt") for p in docs)
    assert not list(tmp_path.rglob("story.txt"))
    srv.stop()


def test_single_deliverable_rule():
    from solus.agent import _single_deliverable as sd
    assert sd("make notes", "make notes.txt with the word world")
    assert not sd("make files", "make a.txt and b.txt")
    assert not sd("reports", "write a pdf for each city")


def test_read_back_request_surfaces_the_workers_answer(tmp_path):
    script = _delegate_script("make notes", "make notes.txt with the word world, then read it back", [
        {"tool_calls": [("shell", {"command": "echo world > notes.txt"})]},
        {"tool_calls": [("file_done", {"path": "notes.txt"})]},
        {"content": "notes.txt says: world"}])
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "make notes.txt with the word world, then read it back", "message_id": 1})
            assert await _until(lambda: any(k == "doc" for k, _ in app.tg.sent))
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    texts = [t for t, _ in app.replies]
    assert any("world" in t for t in texts), texts
    assert not any(t.endswith(", done.") for t in texts)
    srv.stop()


def test_answer_reply_rules():
    from solus.agent import _answer_reply as ar, _WANTS_BACK
    assert ar("Done: world") == "World"
    assert ar("done") == "" and ar("") == ""
    assert _WANTS_BACK.search("make a file then read it back")
    assert not _WANTS_BACK.search("make a pdf of the monsoon")


def test_shared_storage_path_error_is_plain_and_list_ask_caveat():
    from solus import tools
    from solus.agent import _LIST_ASK
    ctx = tools.ToolContext.__new__(tools.ToolContext)
    ctx.cfg = type("C", (), {"data_dir": "/tmp/solus-data-x"})()
    try:
        ctx.data_path("/sdcard/Download")
        assert False
    except ValueError as e:
        assert "shared storage" in str(e) and "invent" in str(e)
    assert _LIST_ASK.search("list the files in /sdcard/Download")
    assert _LIST_ASK.search("how many photos are there")
    assert not _LIST_ASK.search("write a poem")


def test_front_text_after_delegate_never_reaches_the_owner(tmp_path):
    script = {"front": [
        {"tool_calls": [("delegate_task", {"title": "check ports",
                                           "brief": "which port does ssh use"})]},
        {"content": "Still running."}],
        "worker": [{"content": "SSH listens on port 22 on this box."}]}
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "which port does ssh use here", "message_id": 5})
            assert await _until(lambda: any("22" in t for t, _ in app.replies))
            await asyncio.sleep(0.5)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    assert not any("running" in t.lower() for t, _ in app.replies), app.replies
    srv.stop()


def test_front_partial_answer_after_probing_running_task_is_dropped(tmp_path):
    script = {"front": [
        {"tool_calls": [("delegate_task", {"title": "list files",
                                           "brief": "which port does ssh use"})]},
        {"tool_calls": [("list_tasks", {})]},
        {"content": "At least the file a.hprof is there."}],
        "worker": [{"content": "SSH listens on port 22 on this box."}]}
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "which port does ssh use here", "message_id": 5})
            assert await _until(lambda: any("22" in t for t, _ in app.replies))
            await asyncio.sleep(0.5)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    assert not any("at least" in t.lower() for t, _ in app.replies), app.replies
    srv.stop()


def test_phone_storage_request_always_pins_phone_and_files(tmp_path):
    seen = []
    for pin in (["files"], ["phone"], ["shell"]):
        script = {"front": [{"tool_calls": [("delegate_task", {
            "title": "list files", "brief": "list the files in /sdcard/Download",
            "toolsets": pin})]}, {"content": ""}],
            "worker": [{"content": "done"}]}
        app, srv = make_app(tmp_path / str(len(seen)), script)
        app.cfg.phone_enabled = True
        _record(app)
        _orig = app.delegate

        async def _spy(title, brief, *a, **kw):
            seen.append(sorted(kw.get("toolsets") or []))
            return await _orig(title, brief, *a, **kw)
        app.delegate = _spy

        async def go():
            await app.handle({"text": "list the files in /sdcard/Download",
                              "message_id": 7})
            await asyncio.sleep(0.3)
        run(asyncio.wait_for(go(), 60))
        srv.stop()
    assert len(seen) == 3 and all({"phone", "files"} <= set(x) for x in seen), seen


def test_arc_list_files_maps_download_and_flags_owned_only_empty():
    from solus.phone import _map_list_files, _empty_listing
    n, a, e = _map_list_files({"path": "/sdcard/Download"})
    assert (n, a, e) == ("android_list_files",
                         {"location_id": "builtin:downloads", "path": ""}, "")
    n, a, e = _map_list_files({"path": "/sdcard/Download/sub/x"})
    assert a == {"location_id": "builtin:downloads", "path": "sub/x"}
    assert _map_list_files({"path": "/data/x"})[2].startswith("error")
    assert _empty_listing('{"files": []}') and _empty_listing("[]")
    assert not _empty_listing('{"files": [{"name": "a.pdf"}]}')


def test_mcp_falls_back_to_second_token_and_reports_rejection(tmp_path, monkeypatch):
    import httpx
    from solus import phone as P
    t1, t2 = tmp_path / "a", tmp_path / "b"
    t1.write_text("bad"); t2.write_text("good")
    monkeypatch.setenv("SOLUS_ARC_MCP_TOKEN_FILE", str(t2))
    monkeypatch.setenv("HOME", str(tmp_path))
    seen = []

    class FakeC:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            seen.append(headers["Authorization"])
            ok = headers["Authorization"].endswith("good")
            return httpx.Response(200 if ok else 401, json={"result": {"tools": []}},
                                  request=httpx.Request("POST", url))
    monkeypatch.setattr(P.httpx, "AsyncClient", FakeC)
    c = P.McpClient("http://x/mcp", str(t1))
    assert run(c.list_tools()) == [] and len(seen) == 2
    t2.write_text("bad2")
    try:
        run(c.list_tools())
        assert False
    except P.PhoneError as e:
        assert "rejected the token" in str(e)


def test_placeholder_bubble_is_stripped():
    from solus.visible import strip_placeholders
    assert strip_placeholders("(Empty reply \u2013 the \U0001f440 reaction is the ack.)") == ""
    assert strip_placeholders("(empty)") == ""
    assert strip_placeholders("Done (no reply needed here).") .startswith("Done")


def test_file_done_missing_and_shared_paths_are_hints_not_failures(tmp_path):
    import solus.tools as T
    app, srv = make_app(tmp_path, [])
    ctx = T.ToolContext(app.cfg, app.store)
    r = run(T.run_tool("file_done", {"path": "Nope_files.txt"}, ctx, app))
    assert r.startswith("hint:") and "final report" in r
    r = run(T.run_tool("list_files", {"path": "/sdcard/Download"}, ctx, app))
    assert r.startswith("hint:") and "sdcard" in r.lower()
    from solus.agent import _tool_failed
    assert not _tool_failed(r)
    srv.stop()


def test_read_only_ask_does_not_trip_stale_guard_and_live_state_repeat_runs(tmp_path):
    from solus.agent import _is_live_state, _acts_on_world, _READ_ONLY_ASK
    assert _is_live_state("list the files in /sdcard/Download")
    assert _acts_on_world("what files are in /sdcard/Download")
    assert _READ_ONLY_ASK.match("list the files in /sdcard/Download")
    assert not _is_live_state("write a poem about rain")


def test_stale_history_list_is_never_the_answer_for_live_files(tmp_path):
    # history holds an old list; the front peeks at the screen (phone_tree)
    # and answers from it: the backend must run a fresh task instead
    script = {"front": [
        {"tool_calls": [("phone_tree", {})]},
        {"content": "Here are the files currently in Download: 1. old.hprof"}],
        "worker": [{"content": "Download has solus_probe.txt and old.hprof."}]}
    app, srv = make_app(tmp_path, script)
    app.cfg.phone_enabled = True
    _record(app)
    app.store.add_message("main", "assistant", "Files: 1. old.hprof")

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "list the files in /sdcard/Download",
                              "message_id": 9})
            assert await _until(lambda: any("solus_probe" in t for t, _ in app.replies))
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    assert not any("currently" in t.lower() for t, _ in app.replies), app.replies
    srv.stop()


def test_folder_in_ask_gives_expected_title():
    from solus.agent import _FOLDER_IN_ASK as f
    assert f.search("list the files in /sdcard/Download").group(1) == "Download"
    assert f.search("how many in /storage/emulated/0/DCIM/Camera?").group(1) == "Camera"


_LS = """total 120
drwxrws--- 2 u0_a1 media_rw   4096 2026-12-08 02:00 .
drwxrwx--x 9 root  sdcard_rw  4096 2026-12-08 01:00 ..
-rw-rw---- 1 u0_a1 media_rw 53190000 2026-12-07 05:44 2026-12-07_05-44-08_239.hprof
-rw-rw---- 1 u0_a1 media_rw   3310 2026-12-05 19:39 notes one.pdf
drwxrws--- 2 u0_a1 media_rw   4096 2026-12-05 19:00 sub
"""


def test_parse_ls_rows_and_unusable_output():
    from solus.agent import _parse_ls
    rows = _parse_ls(_LS)
    assert rows == ["2026-12-07_05-44-08_239.hprof | 53.19 MB | 2026-12-07",
                    "notes one.pdf | 3.31 KB | 2026-12-05",
                    "sub | 4.10 KB | 2026-12-05"]
    assert _parse_ls("ls: cannot access: Permission denied") is None
    assert _parse_ls("total 0\n") == []


def test_forced_ls_answer_when_access_granted_and_fallback_when_not(tmp_path, monkeypatch):
    import solus.agent as A
    import json as _j

    def go(access):
        script = {"front": [{"tool_calls": [("delegate_task", {
            "title": "count files", "brief": "how many files are in /sdcard/Download"})]},
            {"content": ""}],
            "worker": [{"content": "Done."}]}
        app, srv = make_app(tmp_path / str(access), script)
        app.store.kv_set("device_state", _j.dumps({"all_files_access": access}))
        monkeypatch.setattr(A, "_run_ls", lambda p: _LS)
        _record(app)

        async def run_it():
            d = asyncio.create_task(app._delivery_loop())
            try:
                await app.handle({"text": "how many files are in /sdcard/Download",
                                  "message_id": 3})
                await asyncio.sleep(1.5)
            finally:
                d.cancel()
        run(asyncio.wait_for(run_it(), 60))
        srv.stop()
        return [t for t, _ in app.replies]
    on = go(True)
    assert any("3 items, read from the folder listing" in t for t in on), on
    off = go(False)
    assert not any("3 items" in t for t in off), off


def test_failed_list_read_gates_files_and_taps():
    from solus.agent import _note_list_header
    ctx = types.SimpleNamespace()
    _note_list_header(ctx, "phone_read_list", "error: the screen is not 'x'")
    _note_list_header(ctx, "phone_read_list", "error: the screen is not 'x'")
    assert ctx.list_fails == 2 and not getattr(ctx, "list_rows", None)
    _note_list_header(ctx, "phone_read_list",
                      "3 rows after 1 screens, end of list reached\n1. a\n2. b\n3. c")
    assert ctx.list_fails == 0 and len(ctx.list_rows) == 3


def test_list_files_are_built_from_merged_rows(tmp_path):
    from solus import tools
    rows = ["a.pdf | 1 MB | Dec 1", "b.txt | 2 KB | Dec 2",
            "c.zip | 3 MB | Dec 3", "d.png | 4 KB | Dec 4"]
    ctx = types.SimpleNamespace(list_rows=rows, list_complete=True,
                                list_reliable=True)
    wrong = "a.pdf 2 KB\nb.txt 1 MB\nc.zip\n"
    out = tools._coded_list(ctx, wrong, True)
    assert out.startswith("4 items") and "- a.pdf, 1 MB, Dec 1" in out
    assert "b.txt, 2 KB, Dec 2" in out
    assert tools._coded_list(ctx, "buy milk and eggs", False) is None
    ctx.list_complete = False
    assert tools._coded_list(ctx, wrong, True) is None
    txt = tools._coded_list(types.SimpleNamespace(
        list_rows=rows, list_complete=True), wrong, False)
    assert "2. b.txt, 2 KB, Dec 2" in txt


def test_read_list_refused_when_this_ask_is_not_a_list():
    from solus.agent import _PHONE_STORAGE, _WRITE_DOC_ASK
    notes = "write notes to a text file"
    assert _WRITE_DOC_ASK.search(notes) and not _PHONE_STORAGE.search(notes)
    lst = "list the files in /sdcard/Download"
    assert not _WRITE_DOC_ASK.search(lst)
    both = "write a pdf of the files in /sdcard/Download"
    assert _PHONE_STORAGE.search(both)


def test_list_rows_come_from_the_tool_not_the_cut_text():
    from solus.agent import _note_list_header, _list_reply
    rows = [f"f{i}.txt | {i} KB | 1 Dec" for i in range(1, 33)]
    cut = "32 rows after 6 screens, end of list reached\n" + "\n".join(
        f"{i}. {t}" for i, t in enumerate(rows[:29], 1))
    ctx = types.SimpleNamespace()
    _note_list_header(ctx, "phone_read_list", cut, rows)
    assert len(ctx.list_rows) == 32 and ctx.list_complete
    assert len(_list_reply(ctx, "list files").splitlines()) == 33
    ctx2 = types.SimpleNamespace()      # no rows from the tool: cut text
    _note_list_header(ctx2, "phone_read_list", cut)
    assert len(ctx2.list_rows) == 29 and not ctx2.list_complete


def test_code_built_list_is_delivered_whole(tmp_path):
    from solus.agent import _list_reply
    rows = [f"file-number-{i:02d}-with-a-long-name.pdf | {i}.5 KB | 1 Dec"
            for i in range(1, 33)]
    ctx = types.SimpleNamespace(list_rows=rows, list_complete=True,
                                list_reliable=True)
    text = _list_reply(ctx, "list the files in /sdcard/Download")
    app, srv = make_app(tmp_path, [])
    # quiet hours off: a run between 23 and 7 holds the report instead of
    # sending it, and this asserts what was sent.
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    _record(app)

    async def go():
        await app._deliver({"task_id": None, "ok": True, "text": text,
                            "files": [], "verbatim": True})
    run(asyncio.wait_for(go(), 30))
    sent = [t for k, t in app.tg.sent if k == "text"]
    assert sent and sent[-1].count("file-number-") == 32, sent[-1][-200:]
    assert "incomplete" not in sent[-1]


def test_history_list_stripped_from_a_write_document_reply():
    from solus.agent import _strip_foreign_list
    ctx = types.SimpleNamespace()
    text = ("Created notes.txt with world and confirmed its content. Files "
            "currently visible in Download (as read from the phone "
            "screen): 1. a.sh - 752 B 2. b.pdf - 3 KB 3. c.apk - 12 MB")
    out = _strip_foreign_list(text, "write notes to a text file", ctx)
    assert out == "Created notes.txt with world and confirmed its content."
    # a real list ask, or rows read in this task, is left alone
    assert _strip_foreign_list(text, "list /sdcard/Download", ctx) == text
    ctx.list_rows = ["a"]
    assert _strip_foreign_list(text, "write notes to a text file", ctx) == text


def test_every_module_imports_with_deprecations_as_errors():
    """Python 3.11+ (the phone's interpreter) rejects a regex with a global
    flag such as (?m) in the middle; 3.10 only warns. Import every module
    with that warning turned into an error so it cannot reach the phone."""
    import glob
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    mods = sorted(os.path.basename(p)[:-3]
                  for p in glob.glob(os.path.join(root, "solus", "*.py"))
                  if not p.endswith("__init__.py"))
    code = ("import importlib,sys\nbad=[]\nfor m in sys.argv[1:]:\n"
            "    try: importlib.import_module('solus.'+m)\n"
            "    except DeprecationWarning as e: bad.append((m,str(e)[:90]))\n"
            "    except Exception: pass\nprint(bad)\nsys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-W", "error::DeprecationWarning",
                        "-c", code] + mods, cwd=root, capture_output=True,
                       text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": root})
    assert r.returncode == 0, r.stdout + r.stderr[-300:]


def test_stale_words_in_delegate_never_bounce_the_call(tmp_path):
    """B39/B48: a brief carrying old-task words is rebuilt from the owner's
    message in code at once. No "retry:" round trip, no failed tool row."""
    from solus import agent as A
    app, srv = make_app(tmp_path, [])
    got = {}

    async def fake_delegate(title, brief, **kw):
        got.update(title=title, brief=brief)
        return 7
    app.delegate = fake_delegate
    app._stale_words = lambda t, b, c: {"workspace", "files", "count"}
    app._current_msg_id = 5
    tok = A._TURN_TEXT.set("use the files toolset to make notes.txt with world")

    async def go():
        return await app._front_tool_inner({"function": {
            "name": "delegate_task",
            "arguments": '{"title": "How many files in workspace", '
                         '"brief": "count the files in the workspace"}'}})
    try:
        out = run(asyncio.wait_for(go(), 30))
    finally:
        A._TURN_TEXT.reset(tok)
    assert not out.startswith(("retry", "error")), out
    assert "workspace" not in got["brief"].lower().split("scope:")[0]
    assert "notes.txt" in got["brief"]
    srv.stop()


def test_worker_told_when_shell_is_off(tmp_path):
    from solus import prompts
    app, srv = make_app(tmp_path, [])
    app.cfg.shell_enabled = False
    assert not any(t["function"]["name"] == "shell" for t in T.filter_tools(
        T.worker_catalog(T.ToolContext(app.cfg, app.store), []),
        T.ToolContext(app.cfg, app.store)))
    srv.stop()


def test_front_partial_list_claim_after_delegate_is_dropped(tmp_path):
    """B50: the front said 'contains at least 7 files' before the task
    finished. A live-state ask is answered by the task only."""
    script = {"front": [
        {"tool_calls": [("delegate_task", {
            "title": "List Download", "brief": "list the files in "
            "/sdcard/Download"})]},
        {"content": "The folder contains at least 7 files."}],
        "worker": [{"content": "Done."}]}
    app, srv = make_app(tmp_path, script)
    app.cfg.phone_enabled = True
    _record(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "list the files in /sdcard/Download",
                              "message_id": 1})
            await _until(lambda: _finished(app))
            await asyncio.sleep(0.5)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    assert not any("at least 7" in t for t, _ in app.replies), app.replies
    srv.stop()


def test_stray_still_running_with_nothing_running_is_corrected(tmp_path):
    script = {"front": [{"content": "Still running."}], "worker": []}
    app, srv = make_app(tmp_path, script)
    _record(app)

    async def go():
        await app.handle({"text": "how is it going", "message_id": 2})
        await asyncio.sleep(0.3)
    run(asyncio.wait_for(go(), 30))
    texts = [t for t, _ in app.replies]
    assert not any(t.strip().lower() == "still running." for t in texts), texts
    srv.stop()


def test_plain_list_ask_is_answered_directly_without_model_or_tasks(tmp_path, monkeypatch):
    import solus.agent as A
    import json as _j
    script = {"front": [{"tool_calls": [("delegate_task", {
        "title": "list files", "brief": "list /sdcard/Download"})]},
        {"content": ""}], "worker": [{"content": "Done."}]}
    app, srv = make_app(tmp_path, script)
    app.store.kv_set("device_state", _j.dumps({"all_files_access": True}))
    monkeypatch.setattr(A, "_run_ls", lambda p: _LS)
    _record(app)

    async def run_it():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "list the files in /sdcard/Download",
                              "message_id": 4})
            await asyncio.sleep(0.5)
        finally:
            d.cancel()
    run(asyncio.wait_for(run_it(), 60))
    srv.stop()
    replies = [t for t, _ in app.replies]
    assert any("3 items" in t and "notes one.pdf, 3.31 KB" in t
               for t in replies), replies
    assert srv.requests == []          # no model call at all
    # a list that also wants a report or a sort goes the normal way
    from solus.agent import _LS_EXTRA, _LS_ASK
    assert _LS_EXTRA.search("list the files in /sdcard/Download as a pdf")
    assert not _LS_EXTRA.search("list the files in /sdcard/Download")


def test_read_only_worker_gets_no_plan_pdf_or_file_done():
    from solus import tools
    from solus.agent import _read_only_task
    assert _read_only_task("list files", "list the files in /sdcard/Download")
    assert _read_only_task("Check battery", "what is the battery level")
    # the phone worker's usual wording: not at the start, "open" is fine
    assert _read_only_task("Files in Download",
                           "Open the Files app and list everything in Download")
    assert _read_only_task("Count Download", "count the folders and files")
    assert not _read_only_task("Clean up", "list then delete the old files")
    assert not _read_only_task("list files", "list them and make a pdf")
    assert not _read_only_task("Research phones", "compare phone prices")
    assert not _read_only_task("Write notes", "write notes about the call")
    ctx = types.SimpleNamespace(cfg=types.SimpleNamespace(shell_enabled=True),
                                read_only_task=True)
    names = {t["function"]["name"] for t in tools.worker_catalog(ctx, [])}
    assert not names & {"plan_update", "pdf", "file_done"}
    assert "read_file" in names and "shell" in names
    ctx.read_only_task = False
    names = {t["function"]["name"] for t in tools.worker_catalog(ctx, [])}
    assert {"plan_update", "pdf", "file_done"} <= names
    ctx.read_only_task = True
    out = asyncio.run(tools.run_tool("pdf", {"kind": "prose", "title": "x"}, ctx))
    assert out.startswith("error: this ask only reads")


def test_forced_final_on_errors_states_no_unverified_count(tmp_path):
    from solus.agent import Solus
    from types import SimpleNamespace

    async def go(ctx, model_text):
        async def chat(msgs, **kw):
            return {"content": model_text}
        # THE FAKE CARRIES WHAT THE CODE WRITES THROUGH (12-18): _forced_final
        # records the reason it stopped on the task row, through _kv_set, so a
        # fake without it raised AttributeError before any assertion ran.
        fake = SimpleNamespace(trace=lambda *a, **k: None, _chat=chat,
                               _kv_set=lambda *a, **k: None)
        # and the stop record it writes is the real one (12-19): _forced_final
        # now records the stop through self._note_stop, which the fake did not
        # carry, so the test died on an AttributeError before its first check.
        fake._note_stop = types.MethodType(Solus._note_stop, fake)
        return await Solus._forced_final(
            fake, [], ctx, "errors", 74, steps=15, cap=40, last_tool="plan_update")
    # no rows read: the model's invented tally is dropped
    ctx = SimpleNamespace(files=[], brief_text="list the files in /sdcard/Download")
    status, text = asyncio.run(go(ctx, "31 folder and 31 files in Download."))
    assert status == "failed" and "31" not in text
    assert "Couldn't finish" in text
    # rows really read: built from them, not from the model
    ctx = SimpleNamespace(files=[], brief_text="how many files in Download",
                          list_rows=["a | 1 KB | x", "b | 2 KB | y"],
                          list_complete=False, list_reliable=True)
    status, text = asyncio.run(go(ctx, "31 folder and 31 files"))
    assert status == "failed" and "31" not in text
    assert text.startswith("At least 2 items")
    # other asks keep their partial report, numbers and all
    ctx = SimpleNamespace(files=[], brief_text="find phone prices")
    assert "2 of 5" in asyncio.run(go(ctx, "Found 2 of 5 prices."))[1]
    # a digit-free closing sentence is kept
    ctx = SimpleNamespace(files=[], brief_text="check the screen")
    assert "could not open" in asyncio.run(go(ctx, "I could not open it."))[1]


def test_plain_list_works_with_shell_off_via_scandir(tmp_path, monkeypatch):
    import solus.agent as A
    import json as _j
    d = tmp_path / "dl"
    d.mkdir()
    (d / "b.txt").write_text("hello")
    (d / "A.pdf").write_bytes(b"x" * 2048)
    (d / "sub").mkdir()
    rows = A._scan_dir(str(d))
    assert [r.split(" | ")[0] for r in rows] == ["A.pdf", "b.txt", "sub"]
    assert rows[0].split(" | ")[1] == "2.05 KB" and rows[2].split(" | ")[1] == "folder"
    assert A._scan_dir(str(tmp_path / "nope")) is None
    script = {"front": [{"content": "x"}], "worker": [{"content": "x"}]}
    app, srv = make_app(tmp_path / "app", script)
    app.cfg.shell_enabled = False            # the phone's real config
    app.store.kv_set("device_state", _j.dumps({"all_files_access": True}))
    monkeypatch.setattr(A, "_FOLDER_PATH", re.compile(re.escape(str(d))))
    out = asyncio.run(app._direct_ls(f"list the files in {d}"))
    assert out.startswith("3 items:") and "A.pdf, 2.05 KB" in out and "sub, folder" in out
    assert srv.requests == []
    app.store.kv_set("device_state", _j.dumps({"all_files_access": False}))
    assert asyncio.run(app._direct_ls(f"list the files in {d}")) == ""
    srv.stop()


def test_worker_list_final_follows_the_owner_ask_and_shows_names(tmp_path):
    import json as _j
    from solus.agent import _owner_ask, _list_reply
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}], "worker": []})
    app.store.kv_set("origin_text", _j.dumps({"74": "list the files in /sdcard/Download"}))
    ask = _owner_ask(app.store, 74, "Count rows", "count the folders and files")
    assert ask == "list the files in /sdcard/Download"
    ctx = types.SimpleNamespace(list_rows=["a.pdf | 1 KB | x", "d | folder | y"],
                                list_complete=True, list_reliable=True,
                                list_source="")
    out = _list_reply(ctx, ask)
    assert out.startswith("2 items:") and "a.pdf, 1 KB, x" in out
    assert _owner_ask(app.store, 99, "t", "b") == "t b"
    srv.stop()


def _derived_app(tmp_path, monkeypatch):
    import solus.agent as A
    import json as _j
    d = tmp_path / "Download"
    d.mkdir()
    for n, size, mt in (("small.txt", 10, 1_700_000_000),
                        ("big.pdf", 5000, 1_700_100_000),
                        ("mid.png", 900, 1_700_200_000),
                        ("old.pdf", 2000, 1_600_000_000)):
        f = d / n
        f.write_bytes(b"x" * size)
        os.utime(f, (mt, mt))
    (d / "folder").mkdir()
    script = {"front": [{"content": "x"}], "worker": [{"content": "x"}]}
    app, srv = make_app(tmp_path / "app", script)
    app.cfg.shell_enabled = False
    app.store.kv_set("device_state", _j.dumps({"all_files_access": True}))
    monkeypatch.setattr(A, "_FOLDER_PATH", re.compile(re.escape(str(d))))
    return app, srv, d


def test_count_and_largest_answered_from_scandir(tmp_path, monkeypatch):
    app, srv, d = _derived_app(tmp_path, monkeypatch)
    ask = f"how many files are in {d} and which is the largest?"
    out = asyncio.run(app._direct_ls(ask))
    assert out == "4 files and 1 folder. The largest is big.pdf, 5.00 KB.", out
    assert srv.requests == []
    g = lambda q: asyncio.run(app._direct_ls(q))
    assert g(f"how many pdf files are in {d}") == "2 pdf files."
    assert g(f"which is the smallest file in {d}").startswith(
        "The smallest is small.txt, 10 B")
    assert "mid.png" in g(f"what is the newest file in {d}?")
    assert "old.pdf" in g(f"which is the oldest file in {d}")
    both = g(f"list the files in {d} and which is the largest")
    assert both.startswith("5 items:") and both.endswith("The largest is big.pdf, 5.00 KB.")
    assert g(f"list the pdf files in {d}") == ""      # typed list: normal path
    srv.stop()


def test_read_only_detection_for_count_and_largest_briefs():
    from solus.agent import _read_only_task
    assert _read_only_task("Count files in Download",
                           "Count files in /sdcard/Download and report the largest one")
    assert _read_only_task("Count files", "how many files and which is the largest")
    assert not _read_only_task("Count files", "count them and write a pdf")
    assert not _read_only_task("Tidy", "find the largest and delete it")


def test_derived_folder_answer_is_final_and_screen_tools_off(tmp_path, monkeypatch):
    """The phone text: the scandir answer ends the turn. No delegation from
    the live-state guard, no model call, and a read-only folder task gets
    no phone_launch/phone_tree/phone_read_list."""
    app, srv, d = _derived_app(tmp_path, monkeypatch)
    app.cfg.phone_enabled = True
    text = f"how many files are in {d} and which is the largest?"
    asyncio.run(app.handle({"text": text, "message_id": 7}))
    texts = [t for k, t in app.tg.sent if k == "text"]
    assert texts == ["4 files and 1 folder. The largest is big.pdf, 5.00 KB."], texts
    assert srv.requests == []
    assert app.store.tasks() == []
    ctx = T.ToolContext(app.cfg, app.store)
    ctx.read_only_task = True
    ctx.no_screen = True
    fake = [{"type": "function", "function": {"name": n}} for n in (
        "phone_launch", "phone_tree", "phone_read_list", "plan_update",
        "pdf", "list_files")]
    names = {t["function"]["name"] for t in T.filter_tools(fake, ctx)}
    assert names == {"list_files"}, names
    ctx.no_screen = False
    assert "phone_tree" in {t["function"]["name"]
                            for t in T.filter_tools(fake, ctx)}
    srv.stop()


COMPOUND = ("list the pdf files in /sdcard/Download and tell me which one is "
            "oldest, then open that pdf and summarize it")


def test_compound_folder_ask_has_no_shortcut_and_no_screen(tmp_path, monkeypatch):
    import solus.agent as A
    app, srv, d = _derived_app(tmp_path, monkeypatch)
    ask = COMPOUND.replace("/sdcard/Download", str(d))
    assert asyncio.run(app._direct_ls(ask)) == ""
    monkeypatch.undo()
    assert A._compound_ask(COMPOUND)
    assert not A._compound_ask("list the files in /sdcard/Download")
    assert not A._compound_ask("how many files are in /sdcard/Download")
    assert A._no_screen_task("Oldest pdf", COMPOUND, True)
    assert not A._no_screen_task("Oldest pdf", COMPOUND, False)
    assert not A._no_screen_task("Tap it", "tap the first pdf in /sdcard/Download", True)
    srv.stop()


def test_empty_reply_is_never_emitted_or_kept(tmp_path):
    from solus.appapi import AppAPI
    from solus.store import Store
    api = AppAPI(Store(str(tmp_path)), str(tmp_path), token="t", port=0,
                 on_message=lambda i: None)
    assert api.emit("reply", text="   ") == 0
    assert api.emit("reply", text="") == 0
    assert api.events_since(0) == []
    assert api.store.db.execute(
        "SELECT count(*) FROM app_history").fetchone()[0] == 0
    assert api.emit("reply", text="hi") > 0


def test_text_answer_ask_means_no_document():
    import solus.agent as A
    assert A._text_answer_ask(COMPOUND)
    assert A._text_answer_ask("which is the oldest file")
    assert not A._text_answer_ask("summarize the folder as a pdf")
    assert not A._text_answer_ask("write a document about the oldest file")
    assert not A._text_answer_ask("list the files")


def test_compound_worker_makes_no_summary_pdf_and_replies_in_text(tmp_path):
    ask = COMPOUND
    script = _delegate_script("Oldest pdf summary", ask, [
        {"tool_calls": [("pdf", {"kind": "prose", "title": "Summary", "body": "x" * 1500,
                                 "filename": "oldest-summary.pdf"})]},
        {"tool_calls": [("shell", {"command": "python3 -m pytest -q"})]},
        {"content": "The oldest is old.pdf. It says hello."}])
    app, srv = make_app(tmp_path, script)
    _record(app)
    app.store.kv_set("device_state", '{"all_files_access": true}')

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": ask, "message_id": 1})
            assert await _until(lambda: any(
                k == "text" and "old.pdf" in t for k, t in app.tg.sent))
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    assert not [1 for k, _ in app.tg.sent if k == "doc"]
    srv.stop()


def test_worker_file_tools_reach_shared_storage_with_access(tmp_path, monkeypatch):
    """list_files and read_document on a fake shared root: per-file size
    and mtime, oldest pdf computable in one call; off without access."""
    root = tmp_path / "sdcard"
    dl = root / "Download"
    dl.mkdir(parents=True)
    for n, mt in (("rust-learning-guide-2026.pdf", 1_700_000_000),
                  ("chola.pdf", 1_700_100_000), ("h2.pdf", 1_700_200_000)):
        (dl / n).write_bytes(b"x" * 10)
        os.utime(dl / n, (mt, mt))
    (dl / "n.txt").write_text("hello shared")
    monkeypatch.setattr(T, "SHARED_ROOTS", (str(root),))
    app, srv = make_app(tmp_path / "app", {"front": [{"content": "x"}],
                                           "worker": [{"content": "x"}]})
    ctx = T.ToolContext(app.cfg, app.store)
    try:
        T.read_path(ctx, str(dl))
        assert False, "must refuse without access"
    except ValueError:
        pass
    app.store.kv_set("device_state", '{"all_files_access": true}')
    out = T._list_files({"path": str(dl)}, ctx, None)
    lines = [ln for ln in out.splitlines() if ".pdf" in ln]
    assert len(lines) == 3 and "modified 2023-11-1" in lines[0]
    assert lines[0].startswith("chola.pdf")      # name order; mtime shown per row
    assert min(lines, key=lambda l: l.split("modified ")[1]).startswith("rust-learning")
    assert "hello shared" in T._read_file({"path": str(dl / "n.txt")}, ctx, None)
    try:
        T.read_path(ctx, "/etc/passwd")
        assert False
    except ValueError:
        pass
    try:                                  # writes never leave the data folder
        ctx.data_path(str(dl / "x"))
        assert False
    except ValueError:
        pass
    ctx.no_screen = True
    fake = [{"type": "function", "function": {"name": n}} for n in
            ("phone_mcp", "list_files")]
    assert [t["function"]["name"] for t in T.filter_tools(fake, ctx)] == ["list_files"]
    srv.stop()
