"""Row 2: a worker loop that hits the context cap keeps what it is working
on.

Two things were lost on the cap. agent._trim_worker kept the newest 20
messages as `out[-20:]`, so a transcript of 21 or 22 messages came back
without the system prompt and without the brief at all - the loop carried
on with no task statement. And the cap went straight to that deterministic
digest, so a fare fetched three steps earlier survived only as a tool name
and an 80-char head.

agent.compact_midturn is the mid-turn summarise step now: one light-model
summary of the middle, the brief and the tail verbatim, and the
deterministic trim is the fallback rather than the first move. The
summariser in these tests is a stub, so they prove the wiring and the
order, not the quality of a model's summary.
"""
import asyncio
import json

from solus import compact, llm

BRIEF = ("Book the cheapest direct flight to Delhi on Friday for the "
         "Bangalore office trip. Keep the total under Rs 9,000 including the "
         "seat fee. The invoice must be named delhi-trip.pdf and saved in "
         "the output folder, and the fare you chose must be quoted in the "
         "reply.")

SUMMARY = ("## Goal\nDelhi flight under Rs 9,000, invoice delhi-trip.pdf\n"
           "## Done\nfetched fares\n"
           "## Facts\ncheapest Rs 8,420 on IndiGo 6E-202\n"
           "## Pending\nwrite the pdf\n## Unverified\nNone.")


def _worker_msgs(rounds=15, ckpt=4, big=3000):
    """The list _worker_run builds: system, the brief, tool rounds, and the
    plan checkpoint the loop appends every four steps."""
    msgs = [{"role": "system", "content": "you are solus"},
            {"role": "user", "content": f"Task #1: trip\n\n{BRIEF}"}]
    for i in range(rounds):
        if i and i % ckpt == 0:
            msgs.append({"role": "user", "content":
                         "[plan checkpoint] facts so far, what remains, "
                         "next step."})
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function",
             "function": {"name": "web_fetch",
                          "arguments": '{"url": "https://x.io/%d"}' % i}}]})
        body = ("z" * big + " fare Rs 8,420 on IndiGo 6E-202"
                if i == 2 else f"fare {i}: Rs 8,4{i % 10}0 " + "z" * big)
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": body})
    return msgs


def test_trim_worker_keeps_the_system_prompt_and_the_brief():
    """The smallest case: 22 messages, nothing to digest, and the head was
    the part that fell off."""
    from solus.agent import _trim_worker
    msgs = _worker_msgs(rounds=10, ckpt=99, big=300)
    assert len(msgs) == 22
    out = _trim_worker(msgs)
    assert out[0] == msgs[0], "the system prompt was dropped"
    assert out[1] == msgs[1], "the brief was dropped"


def test_a_capped_worker_keeps_its_system_prompt_and_brief(tmp_path):
    """A provider whose real window is smaller than the one it declares
    refuses the call, so no pre-call estimate could have caught it."""
    from solus import llm as L
    from tests.test_core import make_app, run
    script = {"worker": [{"tool_calls": [("read_file",
                                          {"path": f"big{i}.txt"})]}
                         for i in range(14)] + [{"content": "all done"}],
              "front": []}
    app, srv = make_app(tmp_path, script)
    for p in app.cfg.providers:
        p.context = 32000          # the declared window, optimistic

    async def fake(_prompt):
        return SUMMARY
    app._summarize_light = fake
    tid = app.store.task_create("trip", BRIEF)
    scratch = tmp_path / "out" / f"w{tid}"
    scratch.mkdir(parents=True, exist_ok=True)
    for i in range(14):
        (scratch / f"big{i}.txt").write_text("z" * 300 + " fare Rs 8,420")
    real = app.llm.chat
    seen = {"n": 0}

    async def capped(msgs, **kw):
        if kw.get("task") != "compression":
            seen["n"] += 1
            # step 9 of this list is 22 messages: the length at which
            # out[-20:] used to cut the head off
            if seen["n"] == 10:
                raise L._ContextTooLong("p1")
        return await real(msgs, **kw)
    app.llm.chat = capped
    run(app._worker_run(tid, "trip", BRIEF))
    srv.stop()
    after = [r.get("messages") or [] for r in srv.requests[9:]]
    assert after, "the worker never carried on after the cap"
    assert all(m and m[0].get("role") == "system" for m in after), \
        "a prompt after the cap had no system message"
    assert all("delhi-trip.pdf" in json.dumps(m) for m in after), \
        "the brief was lost after the cap"


def test_the_send_path_trim_never_drops_a_pinned_brief():
    """_fit_messages drops the oldest turn first, and in a worker list the
    oldest turn is the brief. pin_head keeps it whole.

    Since 12-19 old tool output is stubbed before any turn is dropped
    (llm._prune_to_budget), and 40 rounds of stubs fit 6000 tokens - so the
    transcript is long enough that the stubs alone overflow and a drop is
    still what this exercises."""
    msgs = _worker_msgs(rounds=160)
    out, dropped = llm._fit_messages(msgs, [], 512, 6000, pin_head=True)
    text = " ".join(str(m.get("content") or "") for m in out)
    assert dropped, "nothing was trimmed, so this proves nothing"
    assert "delhi-trip.pdf" in text and "Rs 9,000" in text


def test_compact_midturn_summarises_from_the_unpruned_middle():
    from solus.agent import Solus

    class _App:
        def trace(self, *a, **k):
            pass

        async def _summarize_light(self, _p):
            return SUMMARY
    msgs = _worker_msgs(rounds=20)
    out = asyncio.run(Solus.compact_midturn(_App(), msgs, 8000))
    text = " ".join(str(m.get("content") or "") for m in out)
    assert out[:2] == msgs[:2], "the system prompt and the brief must stay"
    assert "Rs 8,420" in text, "the summary's facts did not reach the list"
    assert compact.est_tokens(out) < compact.est_tokens(msgs)


def test_a_failed_summary_falls_back_to_pruning():
    from solus.agent import Solus

    class _App:
        def trace(self, *a, **k):
            pass

        async def _summarize_light(self, _p):
            return ""
    msgs = _worker_msgs(rounds=20)
    out = asyncio.run(Solus.compact_midturn(_App(), msgs, 8000))
    assert len(out) == len(msgs), "pruning must not drop messages"
    assert any("[old result pruned" in str(m.get("content") or "")
               for m in out), "tool output was not pruned"


def test_a_transcript_that_fits_is_left_alone():
    from solus.agent import Solus

    class _App:
        def trace(self, *a, **k):
            pass

        async def _summarize_light(self, _p):
            raise AssertionError("no model call for a transcript that fits")
    msgs = _worker_msgs(rounds=2)
    assert asyncio.run(Solus.compact_midturn(_App(), msgs, 32000)) is msgs


def test_the_tail_is_a_fifth_of_the_window_and_the_brief_is_the_head():
    msgs = _worker_msgs(rounds=30)
    head, _middle, tail = compact.split(msgs, 8000)
    assert head == msgs[:2], "the system prompt and the brief are the head"
    assert compact.est_tokens(tail) <= 8000 * compact.TAIL_FRAC + 400
    assert compact.TAIL_FRAC == 0.20


def test_capped_worker_carries_early_finding_into_retry(tmp_path):
    """Two large tool rounds can hit a smaller-than-declared provider window."""
    from test_core import make_app, run

    brief = "Compare the two verified quotes for trip-202 and report the cheaper one."
    fact = "Verified quote: INR 8427, reference trip-202"
    latest = "Second quote: INR 9180"
    script = {"worker": [{"tool_calls": [("read_file", {"path": "first.txt"})]},
                         {"tool_calls": [("read_file", {"path": "second.txt"})]},
                         {"content": "The lower quote is INR 8427, reference trip-202."}],
              "front": []}
    app, srv = make_app(tmp_path, script)
    try:
        for p in app.cfg.providers:
            p.context = 32000
        tid = app.store.task_create("trip", brief)
        scratch = tmp_path / "out" / f"w{tid}"
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "first.txt").write_text("x" * 2500 + "\n" + fact)
        (scratch / "second.txt").write_text(latest + "\n" + "y" * 2500)
        prompts, attempts = [], []
        real_chat = app.llm.chat

        async def summarize(prompt):
            prompts.append(prompt)
            if fact not in prompt:
                return ""
            return SUMMARY.replace("cheapest Rs 8,420 on IndiGo 6E-202", fact)

        async def capped(msgs, **kwargs):
            if kwargs.get("pin_head"):
                attempts.append(msgs)
                if len(attempts) == 3:
                    raise llm._ContextTooLong("p1")
            return await real_chat(msgs, **kwargs)

        app._summarize_light = summarize
        app.llm.chat = capped
        run(app._worker_run(tid, "trip", brief))
        assert len(attempts) >= 4, "the worker did not retry after the cap"
        assert brief in attempts[3][1]["content"]
        assert any(fact in m.get("content", "")
                   for m in attempts[2] if m.get("role") == "tool"), \
            "the first read did not provide the finding before the cap"
        assert any(fact in p for p in prompts), \
            "provider overflow bypassed compaction of the original finding"
        note = next(m for m in attempts[3] if m.get("role") == "user"
                    and "## Facts" in m.get("content", ""))
        assert fact in note["content"]
        assert any(note["content"] == m.get("content")
                   for req in srv.requests for m in req["messages"])
        call, result = attempts[3][-2:]
        assert result["tool_call_id"] == call["tool_calls"][0]["id"]
        assert latest in result["content"]
        assert compact.est_tokens(attempts[3]) < compact.est_tokens(attempts[2])
        assert app.store.task_get(tid)["status"] == "done"
    finally:
        srv.stop()


def test_capped_worker_keeps_latest_parallel_batch_and_previous_checkpoint():
    msgs = _worker_msgs(rounds=3, big=5000)
    previous = {"role": "user", "content":
                "[earlier steps, summarised to fit the context; checkpoint]\n"
                "## Facts\n" + "prior detail " * 100 + "confirmed old quote INR 8444"}
    msgs.insert(2, previous)
    msgs[-2]["tool_calls"].append({"id": "c3", "function": {
        "name": "web_fetch", "arguments": '{"url": "https://x.io/3"}'}})
    msgs.append({"role": "tool", "tool_call_id": "c3", "content": "latest"})
    msgs.append({"role": "user", "content": "[plan checkpoint] remaining work"})
    head, middle, tail = compact.split(msgs, 0, capped_worker=True)
    assert head == msgs[:2]
    assert tail == msgs[-4:]
    source = compact.render(middle, cap=2000, capped_worker=True)
    assert len(source) <= 2000
    assert "confirmed old quote INR 8444" in source
