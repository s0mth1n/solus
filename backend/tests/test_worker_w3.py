from tests.test_fixes import make_app, run


def test_non_product_task_has_no_price_block(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}], "front": []})
    tid = app.store.task_create("Sort files", "sort my notes folder")
    run(app._worker_run(tid, "Sort files", "sort my notes folder"))
    srv.stop()
    system = srv.requests[0]["messages"][0]["content"]
    assert "announced at launch" not in system
    assert "Task guides available" in system


def test_product_task_keeps_price_rules(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}], "front": []})
    tid = app.store.task_create("Pixel price", "pixel 10 price india")
    run(app._worker_run(tid, "Pixel price", "pixel 10 price india"))
    srv.stop()
    system = srv.requests[0]["messages"][0]["content"]
    assert "announced at launch" in system and "product-prices" in system


def test_front_told_cap_and_never_poll(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    app.cfg.max_workers = 4
    note = app._worker_note()
    srv.stop()
    assert "At most 4 background tasks" in note
    assert "Never poll" in note


def test_done_when_reaches_the_brief(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("delegate_task", {
            "title": "compare phones", "brief": "compare pixel 10 and s26",
            "done_when": "a table with a price per variant"})]},
        {"content": "ok"}]})
    seen = []

    async def fake_delegate(title, brief, origin=None, same_origin_ok=False):
        seen.append(brief)
        app._origin_task[origin] = 1
        return 1
    app.delegate = fake_delegate
    app._delegated_this_turn = app._seen_this_turn = False
    app._current_msg_id = None
    run(app.handle({"text": "compare pixel 10 and s26 for me please",
                    "message_id": 9}))
    srv.stop()
    assert seen and "Done when: a table with a price per variant" in seen[0]


def test_param_descriptions_present_for_delegate():
    from solus import tools
    f = [t for t in tools.FRONT_TOOLS
         if t["function"]["name"] == "delegate_task"][0]["function"]
    props = f["parameters"]["properties"]
    assert all("description" in v for v in props.values())
    assert "done_when" in props


def test_trim_worker_digest_of_dropped_steps():
    from solus.agent import _trim_worker
    msgs = [{"role": "system", "content": "s"},
            {"role": "user", "content": "brief"}]
    for i in range(20):
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"id": f"c{i}", "function": {
                         "name": "web_fetch",
                         "arguments": '{"url": "https://e.example/%d"}' % i}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                     "content": "page body " * 300})
    out = _trim_worker(msgs)
    assert out[2]["role"] == "user" and "Earlier steps" in out[2]["content"]
    assert "https://e.example/0" in out[2]["content"]
    assert len(out[2]["content"]) < 2700
    produced = {c["id"] for m in out if m.get("tool_calls")
                for c in m["tool_calls"]}
    assert all(m["tool_call_id"] in produced for m in out if m["role"] == "tool")


def test_trim_worker_short_transcript_unchanged_shape():
    from solus.agent import _trim_worker
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "b"},
            {"role": "assistant", "content": "x"}]
    assert len(_trim_worker(msgs)) == 3
