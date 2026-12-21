"""Dogfood 12-09 on 5e564bf (1 pass, 5 fail), exact sequences with
real-chain timing (lane-routed HTTP mock with delay steps, no stubs)."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from test_core import turns_called  # noqa: E402


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_1b_quick_question_during_long_turn_answers_from_side_lane(tmp_path):
    """'tell me about rivers' then '28C in F' at +4s: on 5e564bf the
    question was answered at 184s, after the 176s long turn - no side
    lane. The conversion shape never matched the lane gate, and the
    burst window held it. It must be answered by the concurrent light
    call while the long turn is still running. The long-turn text is a
    front-handled one: a start-anchored work verb fast-delegates in code
    now, and a bare statement without a new-request cue sits in
    chain_hold. 'tell me about ...' dodges both gates."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 6, "content": "essay done"}],
        "quick": [{"content": "82.4F"}],
        "worker": []})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 14          # production stitching stays on
    app.cfg.quick_lane_after = 2

    async def go():
        job = asyncio.ensure_future(app.handle(
            {"text": "tell me about rivers in a long essay", "message_id": 1}))
        await asyncio.sleep(4)
        await app.handle({"text": "28C in F", "message_id": 2})
        for _ in range(400):
            if any("82.4F" in t for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            raise AssertionError(f"no quick answer: {_texts(app)}")
        texts = _texts(app)
        qi = next(i for i, t in enumerate(texts) if "82.4F" in t)
        assert not any("essay done" in t for t in texts[:qi]), texts
        # handle() returns once the burst task is spawned; the long
        # turn's reply lands when its front call finishes. Wait for the
        # reply itself.
        for _ in range(400):
            if any("essay done" in t for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"essay never answered: {_texts(app)}")
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
    run(asyncio.wait_for(go(), timeout=40))
    srv.stop()


def test_sb4b_one_liner_never_merges_into_a_job_burst(tmp_path):
    """The one-liner 3s behind the hdfc job merged into its burst: the
    owner saw the stall line quoting '[2 messages, handle each]' and the
    answer was never delivered. A question splits out of a job's burst,
    gets its own answer, and the label never reaches owner-facing text."""
    # the hdfc ask fast-delegates in code (log into ... is clear work):
    # no front call for message 1, so the only front entry is the
    # one-liner's own answer.
    app, srv = make_app(tmp_path, {
        "front": [
            {"content": "Air India was founded in 1989."}],
        "worker": [{"content": "no login\nSTATUS: BLOCKED"}],
        "quick": []})
    app.cfg.burst_debounce = 5       # production default: both sit in it
    app.cfg.chain_hold = 14

    async def go():
        await app.handle({"text": "log into my hdfc bank account and "
                                  "download last month's statement as "
                                  "a pdf", "message_id": 1})
        await asyncio.sleep(3)
        await app.handle({"text": "when was air india founded?",
                          "message_id": 2})
        for _ in range(400):
            if any("1989" in t for t in _texts(app)):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"no answer delivered: {_texts(app)}")
    run(asyncio.wait_for(go(), timeout=40))
    assert any("1989" in t for t in _texts(app)), _texts(app)
    assert not any("[2 messages" in t or "handle each" in t
                   for t in _texts(app)), _texts(app)
    srv.stop()


def test_sb7_failure_never_quotes_a_done_claim(tmp_path):
    """'That one failed: The file fruit_names.txt has been created ...
    ready for delivery.' - a failure message must never carry a
    done-claim; it reports the true state."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        tid = app.store.task_create("fruit file", "write 5 fruit names")
        await app._deliver_inner({
            "task_id": tid, "ok": False,
            "text": "The file fruit_names.txt has been created with "
                    "the five fruit names and is ready for delivery.",
            "files": []})
        p = str(tmp_path / "fruit_names.txt")
        with open(p, "w") as f:
            f.write("apple\nbanana\ncherry\ndate\nfig\n")
        tid2 = app.store.task_create("fruit file 2", "write 5 fruit names")
        await app._deliver_inner({
            "task_id": tid2, "ok": False,
            "text": "The file fruit_names.txt has been created.",
            "files": [p]})
    run(asyncio.wait_for(go(), timeout=15))
    texts = _texts(app)
    fails = [t for t in texts if t.startswith("That one")]
    assert len(fails) == 2, texts
    assert not any("has been created" in t or "ready for delivery" in t
                   for t in fails), fails
    assert "no file or answer exists" in fails[0], fails
    assert "stopped before it finished" in fails[1], fails
    assert any(k == "doc" and b.endswith("fruit_names.txt")
               for k, b in app.tg.sent), app.tg.sent
    srv.stop()


def test_sb1_blocked_job_names_the_missing_login(tmp_path):
    """The hdfc job ended 'blocked on every attempt' naming nothing.
    A worker that ends BLOCKED without calling need_access still gets
    the missing access named, with the grant path, from its own report
    or the ask itself."""
    app, srv = make_app(tmp_path, {
        "front": [
            {"tool_calls": [("delegate_task", {
                "title": "hdfc statement",
                "brief": "log into my hdfc bank account and download "
                         "last month's statement as a pdf"})]},
            {"content": "on it"}],
        "worker": [{"content": "I can't get in without the HDFC login.\n"
                               "STATUS: BLOCKED"}],
        "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        d = asyncio.ensure_future(app._delivery_loop())
        try:
            await app.handle({"text": "log into my hdfc bank account "
                                      "and download last month's "
                                      "statement as a pdf",
                              "message_id": 1})
            for _ in range(400):
                r = app.store.db.execute(
                    "SELECT status FROM tasks WHERE id=1").fetchone()
                if r and r["status"] in ("done", "failed", "blocked"):
                    break
                await asyncio.sleep(0.05)
            for _ in range(200):
                if any("Blocked: I need" in t for t in _texts(app)):
                    break
                await asyncio.sleep(0.05)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), timeout=40))
    r = app.store.db.execute(
        "SELECT status FROM tasks WHERE id=1").fetchone()
    assert r["status"] == "blocked", r["status"]
    blocked = [t for t in _texts(app) if "Blocked: I need" in t]
    assert blocked, _texts(app)
    assert "hdfc bank login" in blocked[0], blocked[0]
    # the report asks in plain words, never for the slug (SB-1 dogfood on
    # 5bcaafa asked for 'granted credentials are missing login'; no-commands
    # E, 12-21 removed the keyword altogether)
    assert "granted" not in blocked[0].lower(), blocked[0]
    assert "carry on" in blocked[0], blocked[0]
    assert "blocked on every attempt" not in blocked[0]
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()


def test_c2_real_flow_stale_row_retires(tmp_path):
    """C2 end-to-end, exact messages, the real flow: extraction now
    writes the 7pm row itself. On 5e564bf the swap's insert deduped
    against it and the supersede never fired - the 6pm row stayed live
    next to the 7pm one."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "noted"}, {"content": "noted, 7pm"}],
        "memory": [
            {"content": "fact: mom's flight lands at 6pm on sunday, "
                        "indigo"},
            {"content": "fact: mom's flight lands at 7pm on sunday, "
                        "indigo"}],
        "supersede": [{"content": "NONE"}] * 4,
        "quick": []})
    app.cfg.auto_memory = True
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": "mom's flight lands at 6pm on sunday, "
                                  "indigo", "message_id": 1})
        for _ in range(200):
            if app.store.db.execute(
                    "SELECT COUNT(*) FROM memory").fetchone()[0]:
                break
            await asyncio.sleep(0.05)
        await app.handle({"text": "no wait, 7pm not 6", "message_id": 2})
        for _ in range(400):
            rows = app.store.db.execute(
                "SELECT text FROM memory WHERE superseded_by IS NULL"
            ).fetchall()
            if rows and all("6pm" not in r["text"].lower().replace(" ", "")
                            for r in rows):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("stale 6pm row still live")
    run(asyncio.wait_for(go(), timeout=60))
    live = app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()
    assert live, "no live row at all"
    assert any("7pm" in r["text"].lower().replace(" ", "") for r in live)
    assert all("6pm" not in r["text"].lower().replace(" ", "")
               for r in live), [r["text"] for r in live]
    srv.stop()
