import asyncio

from solus import compact


def _log(n, big=800):
    msgs = [{"role": "system", "content": "sys"},
            {"role": "user", "content": "find prices for the pixel 10"}]
    for i in range(n):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function",
             "function": {"name": "web_fetch",
                          "arguments": '{"url": "https://x.io/%d"}' % i}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                     "content": f"price {i}: Rs 79,999 " + "x" * big})
    return msgs


SUMMARY = ("## Goal\nPixel 10 prices\n## Done\nfetched 12 pages\n## Facts\n"
           "Rs 79,999 at x.io/3\n## Pending\ncompare\n## Unverified\nNone.")


def test_trigger_only_when_window_is_known_and_exceeded():
    m = _log(12)
    assert compact.needs_compaction(m, 3000)
    assert not compact.needs_compaction(m, 0)
    assert not compact.needs_compaction(m, 200000)


def test_compacts_and_keeps_pairs_valid():
    m = _log(12)
    seen = {}

    async def summ(p):
        seen["p"] = p
        return SUMMARY
    out, did = asyncio.run(compact.compact(m, 4000, summ))
    assert did and out[:2] == m[:2]
    assert "Rs 79,999 at x.io/3" in out[2]["content"]
    assert compact.est_tokens(out) < compact.est_tokens(m) / 2
    # every tool result still follows the call that made it
    ids = set()
    for x in out:
        for c in x.get("tool_calls") or []:
            ids.add(c["id"])
        if x["role"] == "tool":
            assert x["tool_call_id"] in ids
    assert "web_fetch" in seen["p"] and "EXACTLY" in seen["p"]


def test_bad_summary_leaves_transcript_alone():
    m = _log(12)

    async def summ(p):
        return "ok"
    out, did = asyncio.run(compact.compact(m, 4000, summ))
    assert not did and out is m

    async def boom(p):
        raise RuntimeError("down")
    assert asyncio.run(compact.compact(m, 4000, boom))[1] is False


def test_summary_is_redacted():
    m = _log(12)

    async def summ(p):
        return SUMMARY + "\nkey sk-or-v1-abcdefghijklmnop123456"
    out, did = asyncio.run(compact.compact(m, 4000, summ))
    assert did and "abcdefghijklmnop" not in out[2]["content"]



def test_worker_loop_summarises_on_a_small_window(tmp_path):
    """The files go in the worker's own scratch, not in the data dir: a
    worker may read its scratch and the shared output folder and nothing
    else, so fixtures written to the data dir are denied and the window
    never fills - the test then measures the read guard, not compaction."""
    from tests.test_fixes import make_app, run
    script = {"worker": [{"tool_calls": [("read_file",
                                          {"path": f"big{i}.txt"})]}
                         for i in range(10)] + [{"content": "all done"}],
              "front": []}
    app, srv = make_app(tmp_path, script)
    for p in app.cfg.providers:
        p.context = 12000
    asked = []

    async def fake(prompt):
        asked.append(prompt)
        return SUMMARY
    app._summarize_light = fake
    tid = app.store.task_create("t", "fetch pages several times")
    scratch = tmp_path / "out" / f"w{tid}"
    scratch.mkdir(parents=True, exist_ok=True)
    for i in range(10):
        (scratch / f"big{i}.txt").write_text("z" * 5000)
    run(app._worker_run(tid, "t", "fetch pages several times"))
    srv.stop()
    assert asked and app.store.task_get(tid)["status"] == "done"


def test_a_worker_read_of_the_data_dir_is_denied_and_says_so(tmp_path):
    """The guard that moved the fixtures above into the scratch folder: a
    worker may read its own scratch and the shared output folder and
    nothing else in the data dir, and it says so in words rather than
    failing quietly. Pinned here so the guard cannot go silent later and
    leave a test measuring it by accident."""
    from types import SimpleNamespace
    from solus import tools
    (tmp_path / "out" / "w1").mkdir(parents=True)
    (tmp_path / "secrets.json").write_text("{}")
    ctx = SimpleNamespace(cfg=SimpleNamespace(data_dir=str(tmp_path)),
                          data_path=lambda p: str(tmp_path / p),
                          is_worker=True, task_id=1)
    # WHAT IS PRIVATE IS NAMED, NOT WHOLESALE (12-18). The guard used to
    # refuse everything under the data folder except a worker's scratch, and
    # that refused the owner's own files too: a worker told to read list.txt
    # from the data folder was refused, the step never ran, and its report
    # said "I verified the contents" over a step that had been refused. The
    # rule is now solus/deny.py's list - the secrets store and its key, the
    # config, the log, the mcp list, the pairing file, the stop flag - so this
    # test asks about the secrets store, which is the file the 12-11 incident
    # was about, rather than about any file that happens to sit in the folder.
    why = tools._private_guard(ctx, str(tmp_path / "secrets.json"))
    assert why, "the secrets store was not refused"
    assert "secrets store" in why, why
    assert tools._private_guard(
        ctx, str(tmp_path / "out" / "w1" / "big0.txt")) is None
