"""Real-world regression tests for the core agent: loop detection,
tool-failure reporting, approval flow, reply attribution."""
import asyncio
import os

from solus import reacts  # noqa: F401
from tests.test_core import make_app, run, ordered_workers  # noqa: F401


def _record_replies(app):
    app.replies = []
    orig = app.tg.send

    async def send(text, reply_to=None, buttons=None):
        app.replies.append((text, reply_to))
        return await orig(text, reply_to=reply_to, buttons=buttons)
    app.tg.send = send


async def _until(pred, n=400):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _delegate(title="t"):
    return [{"tool_calls": [("delegate_task", {"title": title, "brief": "b"})]},
            {"content": "On it."}]


# ---------- loop detection ----------

def test_same_ok_call_repeated_is_cut_and_task_ends(tmp_path):
    call = {"tool_calls": [("shell", {"command": "echo hi"})]}
    script = _delegate() + [call] * 8 + [{"content": "Pick X. It says hi."}] * 3
    app, srv = make_app(tmp_path, script)
    ordered_workers(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "say hi", "message_id": 1})
            assert await _until(
                lambda: app.store.tasks()
                and app.store.tasks()[0]["status"] != "running")
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 90))
    assert app.store.tasks()[0]["status"] in ("done", "failed")
    # must not have executed the command 8 times
    assert len([r for r in srv.requests]) < 14
    srv.stop()


def test_one_tool_over_use_forces_stop(tmp_path):
    steps = [{"tool_calls": [("shell", {"command": f"echo {i}"})]}
             for i in range(12)]
    script = _delegate() + steps + [{"content": "Pick A. Counted."}] * 3
    app, srv = make_app(tmp_path, script)
    ordered_workers(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "count", "message_id": 2})
            assert await _until(
                lambda: app.store.tasks()
                and app.store.tasks()[0]["status"] != "running")
            await asyncio.sleep(0.3)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 90))
    assert app.store.tasks()[0]["status"] in ("done", "failed")
    assert len(srv.requests) < 17      # 2 front + <=7 tool turns + final
    srv.stop()


# ---------- tool failure reporting ----------

def test_failing_tool_streak_reports_plain_reason_no_trace(tmp_path):
    bad = [{"tool_calls": [("read_file", {"path": f"/nope/{i}"})]}
           for i in range(5)]
    script = _delegate() + bad + [{"content": "Couldn't read it."}] * 3
    app, srv = make_app(tmp_path, script)
    _record_replies(app)
    ordered_workers(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "read nope", "message_id": 3})
            assert await _until(lambda: len(_texts(app)) >= 1)
            await asyncio.sleep(0.3)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 90))
    out = "\n".join(_texts(app))
    assert "Traceback" not in out and "Error(" not in out
    assert "{'" not in out
    srv.stop()


def test_failed_delivery_replies_to_origin_message(tmp_path):
    app, srv = make_app(tmp_path, [])
    _record_replies(app)
    app._task_msg[7] = 123

    async def go():
        await app._deliver({"task_id": 7, "ok": False,
                            "text": "Traceback (most recent call last): x",
                            "files": []})
    run(go())
    assert app.replies and app.replies[0][1] == 123
    assert "Traceback" not in app.replies[0][0]
    srv.stop()


# ---------- approval flow ----------

def _approval_script(cmd="git push origin main"):
    return _delegate() + [
        {"tool_calls": [("shell", {"command": cmd})]},
        {"content": "Pick skip. Did not run it."}]


def test_deny_blocks_command_and_task_still_ends(tmp_path, monkeypatch):
    # THE MARKER NAMES A PATH THAT CAN RUN IN THE MODE THE TEST RUNS IN
    # (main 12-12): the app runs confined, so a marker outside anything bwrap
    # bound would be refused before the card and the test would be asserting a
    # card for a command that cannot run. tmp_path is his folder here; the
    # assertion is untouched.
    monkeypatch.setenv("SOLUS_WORKSPACE_ROOT", str(tmp_path))
    marker = tmp_path / "ran.txt"
    app, srv = make_app(
        tmp_path, _approval_script(f"git push origin main; touch {marker}"))
    ordered_workers(app)

    async def go():
        await app.handle({"text": "ship it", "message_id": 1})
        assert await _until(
            lambda: any("Okay to run this" in t for t in _texts(app)))
        tid = app.store.tasks()[0]["id"]
        await app.handle({"callback_id": "c",
                          "data": f"deny:{next(iter(app.pending_approvals))}",
                          "message_id": 50})
        assert await _until(
            lambda: app.store.tasks()[0]["status"] != "running")
    run(asyncio.wait_for(go(), 60))
    assert not marker.exists()
    assert not app.store.rule_allows("shell:git push")
    srv.stop()


def test_stale_approval_tap_after_resolution_is_harmless(tmp_path):
    app, srv = make_app(tmp_path, _approval_script())
    ordered_workers(app)

    async def go():
        await app.handle({"text": "ship it", "message_id": 1})
        assert await _until(
            lambda: any("Okay to run this" in t for t in _texts(app)))
        tid = app.store.tasks()[0]["id"]
        await app.handle({"callback_id": "c1", "data": f"deny:{tid}",
                          "message_id": 50})
        await asyncio.sleep(0.5)
        # second tap on the same old button (or a tap for a gone task)
        await app.handle({"callback_id": "c2", "data": f"ap:{tid}:always",
                          "message_id": 50})
        await app.handle({"callback_id": "c3", "data": "ap:9999",
                          "message_id": 51})
    run(asyncio.wait_for(go(), 60))
    # a late "always" tap must not create a standing rule for a denied ask
    assert not app.store.rule_allows("shell:git push")
    srv.stop()


def test_never_always_commands_do_not_get_standing_rule(tmp_path):
    app, srv = make_app(tmp_path, _approval_script("git push --force origin main"))
    ordered_workers(app)

    async def go():
        await app.handle({"text": "ship it", "message_id": 1})
        assert await _until(
            lambda: any("Okay to run this" in t for t in _texts(app)))
        tid = app.store.tasks()[0]["id"]
        await app.handle({"callback_id": "c", "data": f"ap:{tid}:always",
                          "message_id": 50})
        await asyncio.sleep(0.5)
    run(asyncio.wait_for(go(), 60))
    assert not app.store.rule_allows("shell:git push")
    srv.stop()


def test_standing_rule_skips_second_ask(tmp_path):
    # MANUAL MODE AND A NON-NETWORK COMMAND (12-16). A command that wants the
    # network is carded on every call and its card carries no action key, so
    # "Always" cannot be granted for one (f7b1e3b6); in smart mode every other
    # carded command is keyless. The scenario this test pinned - a standing
    # rule for "git push origin main" - is no longer a state the product can
    # produce. Manual mode still asks about a medium command, and a keyed one
    # still skips the card once the rule is there.
    app, srv = make_app(tmp_path, _approval_script("git commit -m x"))
    app.cfg.approval_mode = "manual"
    app.store.rule_grant("shell:git commit")
    ordered_workers(app)

    async def go():
        await app.handle({"text": "ship it", "message_id": 1})
        await _until(lambda: app.store.tasks()
                     and app.store.tasks()[0]["status"] != "running")
    run(asyncio.wait_for(go(), 60))
    assert not any("Okay to run this" in t for t in _texts(app))
    srv.stop()


def test_three_denials_cancel_task(tmp_path):
    cmds = [{"tool_calls": [("shell", {"command": c})]} for c in
            ("git push origin a", "git push origin b", "git push origin c",
             "git push origin d")]
    script = _delegate() + cmds + [{"content": "Pick skip. Gave up."}] * 3
    app, srv = make_app(tmp_path, script)
    ordered_workers(app)

    async def go():
        await app.handle({"text": "ship", "message_id": 1})
        n = 0
        for _ in range(600):
            asks = [t for t in _texts(app) if "Okay to run this" in t]
            if len(asks) > n:
                n = len(asks)
                tid = app.store.tasks()[0]["id"]
                await app.handle({"callback_id": f"c{n}",
                                  "data": f"deny:{tid}", "message_id": 60})
            if app.store.tasks()[0]["status"] != "running":
                break
            await asyncio.sleep(0.05)
        assert n <= 3, f"asked {n} times after repeated denial"
    run(asyncio.wait_for(go(), 90))
    srv.stop()


def test_text_approve_command_answers_pending_ask(tmp_path):
    app, srv = make_app(tmp_path, _approval_script())
    ordered_workers(app)

    async def go():
        await app.handle({"text": "ship it", "message_id": 1})
        assert await _until(
            lambda: any("Okay to run this" in t for t in _texts(app)))
        tid = app.store.tasks()[0]["id"]
        await app.handle({"text": f"/approve {tid}", "message_id": 2})
        assert await _until(
            lambda: app.store.tasks()[0]["status"] != "running")
    run(asyncio.wait_for(go(), 60))
    assert app.store.tasks()[0]["status"] in ("done", "failed")
    srv.stop()


# ---------- reply attribution ----------

def test_two_tasks_each_answer_their_own_message(tmp_path):
    """Each task's result is a reply to the message that asked for it. The
    reply text no longer carries the task title, so match on the worker's
    own words (alpha/beta)."""
    script = {"front": [],
              "worker": [{"content": "Alpha result is ready."},
                         {"content": "Beta result is ready."}]}
    app, srv = make_app(tmp_path, script)
    _record_replies(app)

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.delegate("alpha lookup", "a", origin=10)
            await app.delegate("beta lookup", "b", origin=20)
            assert await _until(lambda: sum(
                1 for t, _ in app.replies if "result is ready" in t.lower()) >= 2), app.replies
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 90))
    got = {t: r for t, r in app.replies if "result is ready" in t.lower()}
    # the pairing is by task order of the scripted workers: each reply goes
    # to its own origin, and the two origins differ
    assert sorted(got.values()) == [10, 20], got
    assert [r for t, r in got.items() if "alpha" in t.lower()] != \
        [r for t, r in got.items() if "beta" in t.lower()], got
    srv.stop()


def test_scheduled_or_unknown_task_delivery_has_no_bogus_reply_to(tmp_path):
    app, srv = make_app(tmp_path, [])
    _record_replies(app)

    async def go():
        await app._deliver({"task_id": 4242, "ok": True,
                            "text": "Pick A. All good.", "files": []})
    run(go())
    for t, r in app.replies:
        assert r in (None, 0), (t, r)
    srv.stop()


def test_two_risky_calls_in_one_step_both_get_asked(tmp_path):
    """A model can emit two risky tool calls in one turn: neither may be
    run unasked, and no ask may be silently orphaned."""
    marker = tmp_path / "ran.txt"
    script = _delegate() + [
        {"tool_calls": [("shell", {"command": "git push origin a"}),
                        ("shell", {"command": f"git push origin b; touch {marker}"})]},
        {"content": "Pick skip. Did not run them."}]
    app, srv = make_app(tmp_path, script)
    ordered_workers(app)

    async def go():
        await app.handle({"text": "ship both", "message_id": 1})
        tid = None
        for _ in range(500):
            tasks = app.store.tasks()
            if tasks:
                tid = tasks[0]["id"]
                if tasks[0]["status"] != "running":
                    break
                if any("Okay to run this" in t for t in _texts(app)):
                    # THE TAP CARRIES THE CARD'S OWN ID (main 12-11)
                    await app.handle({"callback_id": "c",
                                      "data": f"deny:{next(iter(app.pending_approvals))}",
                                      "message_id": 70})
            await asyncio.sleep(0.05)
        assert app.store.tasks()[0]["status"] != "running", \
            f"task stuck on an orphaned approval: {_texts(app)}"
    run(asyncio.wait_for(go(), 60))
    assert not marker.exists()
    srv.stop()
