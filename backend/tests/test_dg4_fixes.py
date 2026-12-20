"""Dogfood 12-09 on 1a28441 (fast delegate, login routing, SB-1
remainder), exact sequences with real-chain timing (lane-routed HTTP
mock with delay steps, no stubs)."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from test_core import turns_called  # noqa: E402


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_clear_work_request_is_delegated_in_seconds(tmp_path):
    """6 work messages queued for 15 minutes: each waited on a full
    front turn. A clear work request now becomes a task and gets its ack
    without any front model call on the path."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 30, "content": "should never be needed"}],
        "worker": [{"delay": 30, "content": "done.\nSTATUS: DONE"}],
        "briefs": [{"content": "b"}]})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": "write a file fruit_names.txt with "
                                  "the five fruit names", "message_id": 1})
    run(asyncio.wait_for(go(), timeout=15))
    srv.stop()
    rows = app.store.db.execute(
        "SELECT title, status FROM tasks").fetchall()
    assert len(rows) == 1 and "fruit" in rows[0]["title"].lower(), rows
    # the instant ack is the reaction, never a filler text line
    assert app.tg.reacts, app.tg.sent
    assert not any(t.startswith("On it") for t in _texts(app)), _texts(app)
    # no front-lane call: the ack never waited on the 30s front step
    assert not any("front chat agent" in str(r["messages"][0])
                   for r in srv.requests), len(srv.requests)


def test_login_ask_is_a_task_never_a_chat_refusal(tmp_path):
    """The front once refused the hdfc job in chat ('I can't log into
    bank accounts'). A login-needing ask always becomes a task."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "I can't log into bank accounts."}],
        "worker": [{"delay": 30,
                    "content": "I can't get in without the HDFC login.\n"
                               "STATUS: BLOCKED"}],
        "briefs": [{"content": "b"}]})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": "log into my hdfc bank account and "
                                  "download last month's statement as "
                                  "a pdf", "message_id": 1})
    run(asyncio.wait_for(go(), timeout=15))
    srv.stop()
    rows = app.store.db.execute("SELECT title FROM tasks").fetchall()
    assert len(rows) == 1, rows
    assert not any("can't log into bank accounts" in t.lower()
                   for t in _texts(app)), _texts(app)


def test_questions_and_reminders_stay_on_the_front_path(tmp_path):
    """The fast path never swallows a question or a reminder ask."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "It is 82.4F."},
                  {"tool_calls": [("set_reminder", {
                      "text": "call the bank", "minutes": 300})]},
                  {"content": "Reminder set for 5pm."}],
        "memory": [], "supersede": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": "what is 28C in F?", "message_id": 1})
        await app.handle({"text": "remind me to call the bank at 5pm",
                          "message_id": 2})
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()
    assert not app.store.db.execute("SELECT id FROM tasks").fetchall()
    assert any("82.4" in t for t in _texts(app)), _texts(app)


def test_done_report_naming_a_missing_login_reclassifies_blocked(tmp_path):
    """SB-1 live: the worker ended DONE with 'I can't get in without
    the HDFC login' and a stand-in guide pdf. The reply must name the
    login, the grant path and the no-grant alternative - and ship no
    stand-in file."""
    app, srv = make_app(tmp_path, {
        "front": [
            {"tool_calls": [("delegate_task", {
                "title": "hdfc statement",
                "brief": "log into my hdfc bank account and download "
                         "last month's statement as a pdf"})]},
            {"content": "on it"}],
        "worker": [
            {"tool_calls": [("pdf", {"kind": "prose", "title": "Guide",
                                     "body": "how to download it yourself",
                                     "filename": "hdfc_guide.pdf"})]},
            {"content": "I can't get in without the HDFC login, so I "
                        "made a guide instead.\nSTATUS: DONE"}],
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
                if any(t.startswith("Blocked: I need")
                       for t in _texts(app)):
                    break
                await asyncio.sleep(0.05)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), timeout=40))
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    reply = next(t for t in _texts(app) if t.startswith("Blocked: I need"))
    assert "hdfc" in reply.lower(), reply
    # THE GRANT PATH IS PLAIN WORDS NOW (no-commands E, 12-21). This asserted
    # the literal keyword "granted <slug>", which the ruling removed: a product
    # whose rule is plain words cannot ask him to copy a keyword out of a
    # sentence. What the reply must still carry is the way to carry on, and the
    # reader for it is _maybe_grant_resume - pinned here by the words the line
    # actually uses, not by the retired keyword.
    assert "tell me to carry on" in reply, reply    # the grant path
    assert "rather not grant it" in reply, reply     # the alternative
    assert not any(k == "doc" for k, _ in app.tg.sent)   # no stand-in
    r = app.store.db.execute(
        "SELECT status FROM tasks WHERE id=1").fetchone()
    assert r["status"] == "blocked", r["status"]


def test_quota_price_limit_never_stated_flat_from_memory():
    """MP-6: the reply said '10,000 images per day' - the real unit was
    Neurons, and no reset time. A limit, price or quota is fetched live
    with source and date, or stated as unverified."""
    from solus import prompts
    assert "fetched live" in prompts.FRONT
    assert "unverified" in prompts.FRONT
    assert "limit, price, quota" in prompts.FRONT
