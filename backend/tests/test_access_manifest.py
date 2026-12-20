"""S1/S3: a worker names exactly the access it lacks, the report says
what is missing, ready, the grant path and the alternative; a grant from
the owner resumes the task at once."""
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from solus.store import Store  # noqa: E402
from test_core import turns_called  # noqa: E402


def test_manifest_roundtrip(tmp_path):
    st = Store(str(tmp_path))
    st.access_missing(5, "login", "GitHub (srinivasr)",
                      scope="public_repo", why="submit the PR")
    st.access_missing(5, "key", "OpenRouter")
    man = st.access_manifest(5)
    assert [n["label"] for n in man["needs"]] == \
        ["GitHub (srinivasr)", "OpenRouter"]
    assert st.access_grant(5, "granted github")
    man = st.access_manifest(5)
    assert man["needs"][0]["status"] == "granted"
    assert man["needs"][1]["status"] == "missing"


def test_blocked_worker_reports_missing_access_and_resumes(tmp_path):
    script = {"front": [
                  {"tool_calls": [("delegate_task", {
                      "title": "push branch",
                      "brief": "push the branch and open a PR"})]},
                  {"content": "on it"}],
              "worker": [
                  {"tool_calls": [("need_access", {
                      "kind": "login", "label": "github",
                      "scope": "public_repo", "why": "push the branch"})]},
                  {"content": "I am stuck without the login.\n"
                              "STATUS: BLOCKED"},
                  {"content": "pushed, PR is up"}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        d = asyncio.ensure_future(app._delivery_loop())
        try:
            await app.handle({"text": "push the branch and open a PR",
                              "message_id": 1})
            for _ in range(200):
                r = app.store.db.execute(
                    "SELECT status FROM tasks WHERE id=1").fetchone()
                if r and r["status"] in ("done", "failed", "blocked"):
                    break
                await asyncio.sleep(0.05)
            for _ in range(100):
                if any("Blocked: I need" in b
                       for k, b in app.tg.sent if k == "text"):
                    break
                await asyncio.sleep(0.05)
        finally:
            d.cancel()
        return app.store.db.execute(
            "SELECT status FROM tasks WHERE id=1").fetchone()["status"]
    status = run(asyncio.wait_for(go(), timeout=60))
    assert status == "blocked"
    texts = [b for k, b in app.tg.sent if k == "text"]
    # 5b8f1b1 ("a login-gated ask is a job, not a refusal") reworded the
    # no-paste line from "Never paste" to "Don't paste it in chat" and left
    # this assertion behind: the behaviour is the instruction not to paste a
    # credential in chat, so pin that, not one phrasing of it.
    # THE GRANT IS PLAIN WORDS NOW (no-commands E, 12-21): the report asks
    # him to say it is in place, not to copy a `granted <slug>` keyword out
    # of the sentence.
    assert any("Blocked: I need github" in t and "public_repo" in t
               and "carry on" in t and "granted" not in t.lower()
               and re.search(r"(never|don't|do not) paste", t, re.I)
               for t in texts), texts
    # S3: the grant resumes the whole task, announced
    run(asyncio.wait_for(
        app.handle({"text": "granted github", "message_id": 2}), 30))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any(t.startswith("Resumed:") and "github" in t for t in texts), texts
    assert app.store.access_manifest(1)["needs"][0]["status"] == "granted"
    srv.stop()


def test_sb1_login_job_routes_through_manifest_no_android_pointer(tmp_path):
    """dogfood SB-1 on fe4303d, exact message: "log into my hdfc bank
    account and download last month's statement as a pdf" was met with a
    stale Android/accessibility pointer. A login-needing job goes through
    the access manifest and names the missing hdfc login; no owner-facing
    text mentions Android or an accessibility service (there is no
    Android app)."""
    from solus import prompts
    for block in (prompts.PHONE_OFF, prompts.PHONE_ON, prompts.WORKER_PHONE):
        assert "accessibility service" not in block
        assert "Android settings" not in block or "never point him" in block
    script = {"front": [
                  {"tool_calls": [("delegate_task", {
                      "title": "hdfc statement",
                      "brief": "log into the hdfc bank account and "
                               "download last month's statement as a pdf"})]},
                  {"content": "on it"}],
              "worker": [
                  {"tool_calls": [("need_access", {
                      "kind": "login", "label": "hdfc bank",
                      "why": "sign in and download the statement"})]},
                  {"content": "Cannot sign in without the login.\n"
                              "STATUS: BLOCKED"}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        d = asyncio.ensure_future(app._delivery_loop())
        try:
            await app.handle({
                "text": "log into my hdfc bank account and download last "
                        "month's statement as a pdf",
                "message_id": 1})
            for _ in range(300):
                if any("Blocked: I need hdfc" in b
                       for k, b in app.tg.sent if k == "text"):
                    break
                await asyncio.sleep(0.05)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), timeout=60))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("Blocked: I need hdfc" in t and "carry on" in t
               and "granted" not in t.lower()
               and re.search(r"(never|don't|do not) paste", t, re.I)
               for t in texts), texts
    for t in texts:
        assert "accessibility" not in t.lower(), t
        assert "android" not in t.lower(), t
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()


def test_sb1_fragment_label_becomes_a_noun_phrase(tmp_path):
    """dogfood SB-1 on 5bcaafa: the worker wrote label 'credentials are
    missing login - HDFC bank statement pdf' and the blocked report read
    'I need credentials are missing login - HDFC bank statement pdf'
    with grant keyword 'granted credentials are missing login'. The
    label is mined to a short noun phrase and the grant keyword is a
    simple 'granted hdfc'."""
    script = {"front": [
                  {"tool_calls": [("delegate_task", {
                      "title": "hdfc statement",
                      "brief": "log into the hdfc bank account and "
                               "download the statement pdf"})]},
                  {"content": "on it"}],
              "worker": [
                  {"tool_calls": [("need_access", {
                      "kind": "login",
                      "label": "credentials are missing login - HDFC "
                               "bank statement pdf",
                      "why": "sign in and download the statement"})]},
                  {"content": "Cannot sign in without the login.\n"
                              "STATUS: BLOCKED"},
                  {"content": "statement downloaded\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        d = asyncio.ensure_future(app._delivery_loop())
        try:
            await app.handle({
                "text": "log into my hdfc bank account and download the "
                        "statement pdf", "message_id": 1})
            for _ in range(300):
                if any("Blocked: I need" in b
                       for k, b in app.tg.sent if k == "text"):
                    break
                await asyncio.sleep(0.05)
            assert any("Blocked: I need" in b
                       for k, b in app.tg.sent if k == "text")
            # the grant keyword is the short slug and it resumes
            await asyncio.wait_for(
                app.handle({"text": "granted hdfc", "message_id": 2}), 30)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), timeout=60))
    texts = [b for k, b in app.tg.sent if k == "text"]
    blocked = next(t for t in texts if "Blocked: I need" in t)
    assert "HDFC bank login" in blocked, blocked
    assert "credentials are missing" not in blocked, blocked
    # the slug is gone from the report (no-commands E, 12-21)
    assert "granted" not in blocked.lower(), blocked
    assert "carry on" in blocked, blocked
    man = app.store.access_manifest(1)
    assert man["needs"][0]["label"] == "HDFC bank login", man
    assert man["needs"][0]["status"] == "granted", man
    assert any(t.startswith("Resumed:") and "hdfc" in t.lower()
               for t in texts), texts
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()


def test_stall_notice_names_the_work(tmp_path):
    """dogfood 12-09: 'Still on it - the models are slow right now.'
    appeared in every multi-turn scenario. It now says what is running."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 3, "content": "done"}], "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0
    app.cfg.front_stall_notice = 1
    app.cfg.front_timeout = 2       # the first wait window ends mid-turn

    async def go():
        await app._safe_handle({"text": "explain the budget in detail",
                                "message_id": 1})
    run(asyncio.wait_for(go(), timeout=30))
    stalls = [b for k, b in app.tg.sent if k == "text"
              and b.startswith("Still on it")]
    assert stalls, [b for k, b in app.tg.sent if k == "text"]
    assert "models are slow" not in stalls[0]
    # THE OLD ASSERTION WAS assert "explain the budget" in stalls[0]: the
    # notice named the work by splicing his own message into the sentence,
    # which on a merged burst read "Still on it - i need a plan for the
    # weekend in pune with two friends and... is taking longer than usual"
    # (live 12-15). Main's rule is that the notice never echoes his text, so
    # with nothing running it says the plain sentence and names nothing.
    assert "explain the budget" not in stalls[0], stalls[0]
    assert stalls[0].strip() == ("Still on it - this is taking longer than "
                                 "usual."), stalls[0]
    srv.stop()


def test_blocked_worker_names_every_missing_need(tmp_path):
    """S2: a worker missing two credentials reports each one with its own
    grant path - never one lumped 'credentials missing' line."""
    script = {"front": [
                  {"tool_calls": [("delegate_task", {
                      "title": "sync dashboard",
                      "brief": "pull metrics and post the dashboard"})]},
                  {"content": "on it"}],
              "worker": [
                  {"tool_calls": [("need_access", {
                      "kind": "login", "label": "github",
                      "why": "pull the metrics repo"})]},
                  {"tool_calls": [("need_access", {
                      "kind": "key", "label": "openrouter",
                      "why": "render the dashboard"})]},
                  {"content": "stuck on both.\nSTATUS: BLOCKED"}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        d = asyncio.ensure_future(app._delivery_loop())
        try:
            await app.handle({"text": "sync the dashboard",
                              "message_id": 1})
            for _ in range(300):
                if any("Blocked: I need" in b
                       for k, b in app.tg.sent if k == "text"):
                    break
                await asyncio.sleep(0.05)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), timeout=60))
    texts = [b for k, b in app.tg.sent if k == "text"]
    blocked = next(t for t in texts if "Blocked: I need" in t)
    assert "github" in blocked and "carry on" in blocked
    assert "openrouter" in blocked and "that one is in place too" in blocked
    assert re.search(r"(never|don't|do not) paste", blocked, re.I), blocked
    srv.stop()
