"""Changes he asks for in plain words, with a card before anything lands.

Solus has no commands (docs/VISION.md). The four things that change something
he already has - cancel a scheduled job, put back a copy of his data, restore
a memory page, update the installed version - were reachable only as
/unschedule, /restore, /memory-restore and /update. They are now the kinds of
the `change` tool, and all four have the same shape:

  the exact thing is named back to him on a card, nothing changes before the
  tap, and a denial, an expiry or a second tap changes nothing.

Each test drives a real `app.handle` turn with the words he would type. The
tool's own answer is read back from the model's next request, because the
sentence he is told is the tool's return value and a test that asserts a
scripted reply would be asserting its own fixture.

`_command` is never entered: the plain path is the point.
"""
import asyncio
import os
import time

from stick import migrations, vault
from test_core import make_app


def run(coro):
    return asyncio.run(coro)


def texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def tool_results(srv):
    """Every tool result the model was handed, in order."""
    out = []
    for body in srv.requests:
        for m in (body.get("messages") or []):
            if (m or {}).get("role") == "tool":
                out.append(str(m.get("content") or ""))
    return out


def script(args, answer="ok"):
    """One turn: the tool call he would produce, then a plain reply."""
    return {"front": [{"tool_calls": [("change", args)]},
                      {"content": answer}],
            "worker": []}


def drive(app, text, answer="ap", mid=1):
    """One real turn; when its card is up, answer it and let the turn finish.

    `answer` is "ap", "deny" or None (leave the card waiting and stop the
    turn). Returns the card's id.
    """
    async def go():
        task = asyncio.create_task(app.handle({"text": text,
                                               "message_id": mid}))
        tid = None
        for _ in range(400):
            await asyncio.sleep(0.02)
            live = [k for k, p in app.pending_approvals.items()
                    if not p.get("answered")]
            if live:
                tid = max(live)
                break
        if tid is None:
            task.cancel()
            raise AssertionError(f"no card was raised: {app.tg.sent!r}")
        if answer:
            await app._callback({"data": f"{answer}:{tid}",
                                 "callback_id": f"cb{tid}",
                                 "message_id": 90 + tid})
        await asyncio.wait_for(task, 60)
        return tid
    return run(go())


def take_copy(app, tag="tasks.ack_sent"):
    data = str(app.cfg.data_dir)
    return migrations.backup(os.path.join(data, "solus.db"), data, tag)


# ---------- unschedule ----------

def test_a_job_is_cancelled_only_after_the_card_is_tapped(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "unschedule",
                                          "query": "water filter"}))
    sid = app.store.schedule_add(86400, time.time() + 3600,
                                 "check the water filter price")
    try:
        # the turn parks on the card: the job is untouched while it waits
        async def go():
            task = asyncio.create_task(app.handle(
                {"text": "cancel the water filter one", "message_id": 1}))
            for _ in range(400):
                await asyncio.sleep(0.02)
                if app.pending_approvals:
                    break
            assert app.store.schedule_get(sid)["active"] == 1, (
                "the job was cancelled before he answered the card")
            tid = max(app.pending_approvals)
            await app._callback({"data": f"ap:{tid}", "callback_id": "cb",
                                 "message_id": 91})
            await asyncio.wait_for(task, 60)
        run(go())
        assert app.store.schedule_get(sid)["active"] == 0
        assert any("water filter" in r for r in tool_results(srv)), \
            tool_results(srv)
        assert any("Cancelled" in r for r in tool_results(srv)), \
            tool_results(srv)
    finally:
        srv.stop()


def test_a_denied_cancel_changes_nothing_and_says_so(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "unschedule",
                                          "query": "the news"}))
    sid = app.store.schedule_add(86400, time.time() + 3600,
                                 "read me the news at seven")
    try:
        drive(app, "cancel the seven o'clock news job", answer="deny")
        assert app.store.schedule_get(sid)["active"] == 1
        assert any(r.startswith("denied:") for r in tool_results(srv)), \
            tool_results(srv)
        assert any("still scheduled" in r for r in tool_results(srv)), \
            tool_results(srv)
    finally:
        srv.stop()


def test_a_name_that_fits_two_jobs_asks_and_cancels_neither(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "unschedule",
                                          "query": "the invoice"}))
    a = app.store.schedule_add(86400, time.time() + 3600,
                               "send the weekly invoice")
    b = app.store.schedule_add(86400, time.time() + 7200,
                               "send the monthly invoice")
    try:
        # no card is raised at all: the tool answers with the question
        run(app.handle({"text": "cancel the invoice job", "message_id": 1}))
        assert not app.pending_approvals
        assert app.store.schedule_get(a)["active"] == 1
        assert app.store.schedule_get(b)["active"] == 1
        assert any(r.startswith("ambiguous:") for r in tool_results(srv)), \
            tool_results(srv)
    finally:
        srv.stop()


def test_an_expired_card_does_not_cancel_the_job(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "unschedule",
                                          "query": "the bins"}))
    sid = app.store.schedule_add(86400, time.time() + 3600,
                                 "put the bins out")
    try:
        async def go():
            task = asyncio.create_task(app.handle(
                {"text": "cancel the bins job", "message_id": 1}))
            for _ in range(400):
                await asyncio.sleep(0.02)
                if app.pending_approvals:
                    break
            tid = max(app.pending_approvals)
            app.pending_approvals[tid]["expires"] = time.time() - 1
            await app._callback({"data": f"ap:{tid}", "callback_id": "cb",
                                 "message_id": 91})
            await asyncio.wait_for(task, 60)
        run(go())
        assert app.store.schedule_get(sid)["active"] == 1
        assert any("Card expired" in b for k, b in app.tg.sent if k == "cb")
    finally:
        srv.stop()


def test_a_second_tap_does_not_cancel_twice(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "unschedule",
                                          "query": "the bins"}))
    sid = app.store.schedule_add(86400, time.time() + 3600,
                                 "put the bins out")
    try:
        async def go():
            task = asyncio.create_task(app.handle(
                {"text": "cancel the bins job", "message_id": 1}))
            for _ in range(400):
                await asyncio.sleep(0.02)
                if app.pending_approvals:
                    break
            tid = max(app.pending_approvals)
            await app._callback({"data": f"ap:{tid}", "callback_id": "cb1",
                                 "message_id": 91})
            await asyncio.wait_for(task, 60)
            # the same tap again, after the card is answered
            await app._callback({"data": f"ap:{tid}", "callback_id": "cb2",
                                 "message_id": 91})
        run(go())
        assert app.store.schedule_get(sid)["active"] == 0
        cancels = [r for r in tool_results(srv) if "Cancelled" in r]
        assert len(cancels) == 1, tool_results(srv)
        assert any("Not waiting" in b or "Already answered" in b
                   for k, b in app.tg.sent if k == "cb")
    finally:
        srv.stop()


# ---------- restore ----------

def test_a_copy_is_put_back_only_after_the_card_is_tapped(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "restore",
                                          "name": "pre-migration"}))
    app.store.remember("fact", "the invoice was paid on the 14th")
    take_copy(app)
    try:
        drive(app, "put back the copy from before the migration")
        got = [r for r in tool_results(srv) if "Restored" in r]
        assert got and "schema" in got[0], tool_results(srv)
    finally:
        srv.stop()


def test_a_denied_restore_leaves_the_data_alone(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "restore",
                                          "name": "pre-migration"}))
    take_copy(app)
    try:
        drive(app, "go back to the copy from before the migration",
              answer="deny")
        assert any(r.startswith("denied:") for r in tool_results(srv)), \
            tool_results(srv)
        assert not [r for r in tool_results(srv) if "Restored " in r]
    finally:
        srv.stop()


# ---------- memory restore ----------

def _page_with_history(app):
    """A memory page with two revisions, so HEAD~1 has something to give."""
    data = str(app.cfg.data_dir)
    vault.git_init(data)
    vault.append_fact(app.store, "fact", "the boiler is serviced in March")
    vault.git_commit(data, "first")
    vault.append_fact(app.store, "fact", "the boiler is serviced in April")
    vault.git_commit(data, "second")
    rows = app.store.vault_index_list()
    assert rows, "the page was not indexed"
    return f"{rows[0]['kind']}/{rows[0]['slug']}"


def test_a_memory_page_is_restored_only_after_the_card_is_tapped(tmp_path):
    args = {"kind": "memory_restore", "ref": ""}
    app, srv = make_app(tmp_path, script(args))
    try:
        ref = _page_with_history(app)
        args["ref"] = ref            # the script holds this same dict
        drive(app, "bring back that boiler memory page")
        got = [r for r in tool_results(srv) if "Restored" in r]
        assert got and ref in got[0], tool_results(srv)
        assert any("from HEAD~1" in r for r in tool_results(srv))
    finally:
        srv.stop()


def test_a_memory_restore_he_denied_changes_nothing(tmp_path):
    args = {"kind": "memory_restore", "ref": ""}
    app, srv = make_app(tmp_path, script(args))
    try:
        ref = _page_with_history(app)
        args["ref"] = ref
        drive(app, "put the boiler page back", answer="deny")
        assert any(r.startswith("denied:") for r in tool_results(srv)), \
            tool_results(srv)
        assert not [r for r in tool_results(srv) if "Restored " in r]
    finally:
        srv.stop()


# ---------- update ----------

# THE UPDATE IS DRIVEN AT THE CARD PATH, NOT THROUGH app.handle, AND THE
# REASON IS A FINDING RATHER THAN A PREFERENCE: "update yourself to the
# newest" is taken by the fast-delegate gate before the front turn sees it, so
# the turn that could call `change` is racing a worker that is refused the
# tool. That gate is not this part's file; the card path itself is, and it is
# what these two pin. Reported to main with the traces.

def _ctx(app):
    import types
    return types.SimpleNamespace(store=app.store, cfg=app.cfg,
                                 is_worker=False, task_id=None)


def _update_drive(app, answer):
    """Run the update card path; answer its card. Returns the sentence."""
    async def go():
        task = asyncio.create_task(app._change_update({}, _ctx(app)))
        for _ in range(200):
            await asyncio.sleep(0.02)
            if app.pending_approvals:
                break
        tid = max(app.pending_approvals)
        await app._callback({"data": f"{answer}:{tid}", "callback_id": "cb",
                             "message_id": 91})
        return await asyncio.wait_for(task, 60)
    return run(go())


def test_updating_himself_asks_first_and_runs_once(tmp_path, monkeypatch):
    from stick import update as update_mod
    monkeypatch.setattr(update_mod, "state", lambda: {
        "managed": True, "can_run": True,
        "command": "git -C /srv/solus pull && /srv/solus/bin/solus-ctl restart"})
    calls = []
    monkeypatch.setattr(update_mod, "run",
                        lambda: (calls.append(1), {"ok": True})[1])
    monkeypatch.setattr(update_mod, "summary",
                        lambda r, prefix="": "Updated to the newest commit.")
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        out = _update_drive(app, "ap")
        assert calls == [1], calls
        assert out == "Updated to the newest commit.", out
        assert any("Updating." in t for t in texts(app)), texts(app)
    finally:
        srv.stop()


def test_a_denied_update_runs_nothing(tmp_path, monkeypatch):
    from stick import update as update_mod
    monkeypatch.setattr(update_mod, "state", lambda: {
        "managed": True, "can_run": True, "command": "solus-ctl update"})
    calls = []
    monkeypatch.setattr(update_mod, "run",
                        lambda: (calls.append(1), {"ok": True})[1])
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        out = _update_drive(app, "deny")
        assert calls == [], calls
        assert out.startswith("denied:"), out
    finally:
        srv.stop()


def test_an_unmanaged_box_says_so_instead_of_offering_a_card(tmp_path):
    from stick import update as update_mod
    app, srv = make_app(tmp_path, script({"kind": "update"}))
    try:
        run(app.handle({"text": "update yourself", "message_id": 1}))
        assert not app.pending_approvals
        assert any(r == update_mod.report(update_mod.state())
                   for r in tool_results(srv)), tool_results(srv)
    finally:
        srv.stop()


# ---------- the plain cancel lane, and the words that answer a card ----------

def test_the_cancel_lane_asks_before_it_cancels_a_reminder(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}],
                                   "worker": []})
    rid = app.store.reminder_add(time.time() + 3600, "stretch")

    async def go():
        task = asyncio.create_task(app.handle(
            {"text": "cancel the stretch reminder", "message_id": 1}))
        for _ in range(200):
            await asyncio.sleep(0.02)
            if app.pending_approvals:
                break
        assert app.store.db.execute(
            "SELECT id FROM reminders WHERE id=?", (rid,)).fetchone(), (
            "the reminder was cancelled before he answered the card")
        tid = max(app.pending_approvals)
        await app._callback({"data": f"deny:{tid}", "callback_id": "cb",
                             "message_id": 91})
        await asyncio.wait_for(task, 60)
    try:
        run(go())
        assert app.store.db.execute(
            "SELECT id FROM reminders WHERE id=?", (rid,)).fetchone()
        assert any("Not cancelled" in t for t in texts(app)), texts(app)
    finally:
        srv.stop()


def test_a_plain_yes_answers_the_one_card_that_is_waiting(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "unschedule",
                                          "query": "bins"}))
    sid = app.store.schedule_add(86400, time.time() + 3600,
                                 "put the bins out")
    try:
        async def go():
            task = asyncio.create_task(app.handle(
                {"text": "cancel the bins job", "message_id": 1}))
            for _ in range(200):
                await asyncio.sleep(0.02)
                if app.pending_approvals:
                    break
            # the words he would type, on the same channel, in its own turn
            await app.handle({"text": "yes", "message_id": 2})
            await asyncio.wait_for(task, 60)
        run(go())
        assert app.store.schedule_get(sid)["active"] == 0
    finally:
        srv.stop()


def test_a_yes_with_no_card_open_changes_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}],
                                   "worker": []})
    sid = app.store.schedule_add(86400, time.time() + 3600, "put the bins out")
    try:
        run(app.handle({"text": "yes", "message_id": 1}))
        assert app.store.schedule_get(sid)["active"] == 1
        assert not app.pending_approvals
    finally:
        srv.stop()


def test_only_his_own_message_answers_a_card(tmp_path):
    app, srv = make_app(tmp_path, script({"kind": "unschedule",
                                          "query": "bins"}))
    sid = app.store.schedule_add(86400, time.time() + 3600, "put the bins out")
    app.tg.owner_id = 4242
    try:
        async def go():
            task = asyncio.create_task(app.handle(
                {"text": "cancel the bins job", "message_id": 1}))
            for _ in range(200):
                await asyncio.sleep(0.02)
                if app.pending_approvals:
                    break
            # someone else's message, through the door that answers cards
            await app._approval_cmd("yes", {"from_id": 999,
                                            "message_id": 2}, True)
            assert app.store.schedule_get(sid)["active"] == 1
            assert any("Only you can answer" in t for t in texts(app)), \
                texts(app)
            tid = max(app.pending_approvals)
            await app._callback({"data": f"deny:{tid}", "callback_id": "cb",
                                 "message_id": 91})
            await asyncio.wait_for(task, 60)
        run(go())
    finally:
        srv.stop()
