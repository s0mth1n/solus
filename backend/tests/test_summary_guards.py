"""Verbatim line, no invented plans, versions, rebuild from archive."""
import asyncio
import json

import pytest

from stick import summ
from stick.store import Store
from test_appapi import make, req, run


def test_prompt_has_the_verbatim_line_and_no_plan_rule():
    p = summ.PROMPT
    assert "name, number, date, code and ID exactly verbatim" in p
    assert "Do not add next steps" in p


def test_enforce_verbatim_restores_dropped_codes():
    prev = "Order A7X-9921 placed 2026-11-03."
    new = "He placed an order earlier."
    out = summ.enforce_verbatim(new, [prev, "pin is 4417 for gate"])
    assert "A7X-9921" in out and "2026-11-03" in out and "4417" in out
    assert summ.enforce_verbatim("has A7X-9921 here", ["A7X-9921"]) == \
        "has A7X-9921 here"
    assert summ.enforce_verbatim("", []) == ""


def test_enforce_verbatim_never_copies_secrets_or_huge_tokens():
    key = "sk-or-v1-" + "a1b2" * 12
    out = summ.enforce_verbatim("short", ["key " + key, "x1" * 40])
    assert key not in out and "x1" * 40 not in out


def test_strip_plans_removes_invented_todos():
    t = ("He likes tea.\nNext steps: email Asha.\n- To-do: buy milk\n"
         "Booked flight. Pending tasks: call dad. Done.\nPlan: relax")
    out = summ.strip_plans(t)
    assert "email Asha" not in out and "buy milk" not in out
    assert "call dad" not in out and "relax" not in out
    assert "He likes tea." in out and "Booked flight." in out


def _agent(tmp_path, replies):
    from test_core import make_app
    app, srv = make_app(tmp_path, replies)
    app.cfg.history_messages = 4
    return app, srv


def _fill(app, n):
    for i in range(n):
        app.store.add_message("chat", "user" if i % 2 == 0 else "assistant",
                              f"message {i} code Q{i:04d}x")


def test_roll_keeps_codes_versions_and_strips_plans(tmp_path):
    app, srv = _agent(tmp_path, [{"content":
        "He chatted a lot about codes. Next steps: nothing real. "
        "Long enough summary text to pass the length check ok."}])
    _fill(app, 60)
    assert run(app._roll_summary()) is True
    sm = app.store.chat_summary()
    assert "Next steps" not in sm["text"] and "Q0039x" in sm["text"]
    assert len(app.store.summary_versions()) == 1
    srv.stop()


def test_roll_model_failure_falls_back_and_still_versions(tmp_path):
    app, srv = _agent(tmp_path, [])
    _fill(app, 60)
    assert run(app._roll_summary()) is True
    assert app.store.chat_summary()["upto"] > 0
    assert app.store.summary_versions()
    srv.stop()


def test_rebuild_from_archive_5k_messages(tmp_path):
    app, srv = _agent(tmp_path, [])
    _fill(app, 5000)
    r = run(app.rebuild_summary(step=500))
    sm = app.store.chat_summary()
    assert r["steps"] >= 2 and sm["text"]
    assert sm["upto"] > 4900
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM messages").fetchone()[0] == 5000   # archive intact
    srv.stop()


def test_rebuild_with_nothing_to_fold_keeps_old_summary(tmp_path):
    app, srv = _agent(tmp_path, [])
    app.store.chat_summary_set("old good summary", 3)
    _fill(app, 3)
    run(app.rebuild_summary())
    assert app.store.chat_summary()["text"] == "old good summary"
    srv.stop()


def test_summary_routes(tmp_path):
    async def go():
        api, _ = make(tmp_path)
        api.store.chat_summary_set("one", 1)
        api.store.chat_summary_set("two", 2)
        await api.start()
        s, r = await req(api, "GET", "/v1/summary/versions")
        v = json.loads(r)["versions"]
        assert s == 200 and [x["upto"] for x in v] == [2, 1]
        s, _ = await req(api, "POST", "/v1/summary/restore", {"id": v[1]["id"]})
        assert s == 200 and api.store.chat_summary()["text"] == "one"
        assert (await req(api, "POST", "/v1/summary/restore", {"id": 999}))[0] == 404
        assert (await req(api, "POST", "/v1/summary/restore", {"id": "x"}))[0] == 400
        assert (await req(api, "POST", "/v1/summary/rebuild"))[0] == 404  # no hook
        assert (await req(api, "GET", "/v1/summary/rebuild"))[0] == 405
        await api.stop()
    run(go())
