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
    from tests.test_fixes import make_app, run
    for i in range(10):
        (tmp_path / f"big{i}.txt").write_text("z" * 5000)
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
    run(app._worker_run(tid, "t", "fetch pages several times"))
    srv.stop()
    assert asked and app.store.task_get(tid)["status"] == "done"
