"""Real-world regression tests for the core agent: loop detection,
tool-failure reporting, approval flow, reply attribution."""
import asyncio
import os

import pytest

from stick import reacts  # noqa: F401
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
            # the row ends before the line about it is delivered: keep the
            # delivery running until it is, or 20 s (12-24: on a loaded CI
            # runner the delivery was cancelled first and only the start line
            # had been sent). The assert below still decides.
            await _until(lambda: any("repeating" in t.lower()
                                     for t in _texts(app)))
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 90))
    # A REPEAT STOP IS BLOCKED (main 12-18, 1e6c7a8b). The row ended "failed"
    # when this was written and the vocabulary had no word for a run that ran
    # out of new things to try; the seal files that stop as blocked now, and
    # test_fixes::test_identical_calls_hard_break_forces_final pins the same
    # shape by name. The property this test exists for is unchanged: the loop
    # is cut (the command does not run eight times) and the task ends instead
    # of staying "running".
    assert app.store.tasks()[0]["status"] == "blocked"
    # AND HE IS TOLD WHY: a blocked row with generic wording would lose the
    # one fact he can act on - that the run kept asking for the same step.
    said = "\n".join(_texts(app))
    assert "repeating" in said.lower(), said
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


@pytest.mark.usefixtures("proven_sandbox")
def test_deny_blocks_command_and_task_still_ends(tmp_path, monkeypatch):
    # THE MARKER NAMES A PATH THAT CAN RUN IN THE MODE THE TEST RUNS IN
    # (main 12-12): the app runs confined, so a marker outside anything bwrap
    # bound would be refused before the card and the test would be asserting a
    # card for a command that cannot run. tmp_path is his folder here; the
    # assertion is untouched.
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(tmp_path))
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


@pytest.mark.usefixtures("proven_sandbox")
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


@pytest.mark.usefixtures("proven_sandbox")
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


@pytest.mark.usefixtures("proven_sandbox")
def test_a_plain_yes_answers_the_pending_ask(tmp_path):
    """F (12-21) took /approve off the chat path. Its plain door is C's: a
    plain yes settles the NEWEST pending gate, which is the one this test
    has up. Approving a gate by id has no plain form and none is invented
    here."""
    app, srv = make_app(tmp_path, _approval_script())
    ordered_workers(app)

    async def go():
        await app.handle({"text": "ship it", "message_id": 1})
        assert await _until(
            lambda: any("Okay to run this" in t for t in _texts(app)))
        await app.handle({"text": "yes", "message_id": 2})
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


def _watch(app, monkeypatch):
    """Record the asks, the cards and the commands that really ran, in order.

    THREE THINGS THIS DOES NOT DO, each of them a bug this test had:
    - it does not decide a card is on screen by searching app.tg.sent for the
      card text. That list is history: the first card stays in it forever, so
      after the first ask every later tick looked like a card, and the tick
      that landed between two asks tapped an empty pending_approvals and the
      coroutine raised StopIteration. A detector that reads history instead of
      the current state fails for a reason unrelated to what it tests.
    - it does not take "did not run" from a marker file. A command that names
      a path outside the shell's own space is refused before any card, so a
      marker under pytest's tmp_path proves the path rule fired, not that an
      approval held the command back.
    - it does not tap a key it has not read from the live dict.
    """
    from stick import shellrun
    events = []
    orig_run = shellrun.run

    def run_hook(cmd, *a, **k):
        events.append(("run", str(cmd)))
        return orig_run(cmd, *a, **k)
    monkeypatch.setattr(shellrun, "run", run_hook)

    orig_ask = app._ask_approval

    async def ask_hook(task_id, command, *a, **k):
        events.append(("ask", str(command)))
        return await orig_ask(task_id, command, *a, **k)
    app._ask_approval = ask_hook

    orig_send = app.tg.send

    async def send_hook(text, *a, **k):
        if "Okay to run this" in str(text):
            events.append(("card", str(text)))
        return await orig_send(text, *a, **k)
    app.tg.send = send_hook
    return events


async def _drive(app, events, answer="deny"):
    """Tap each live approval once, in the order they appear."""
    tapped = set()
    await app.handle({"text": "ship both", "message_id": 1})
    for _ in range(500):
        tasks = app.store.tasks()
        if tasks and tasks[0]["status"] != "running":
            return
        pend = [k for k in app.pending_approvals if k not in tapped]
        if pend:
            key = pend[0]
            tapped.add(key)
            events.append(("tap", answer, key))
            verb = "ap" if answer == "approve" else "deny"
            # THE TAP CARRIES THE CARD'S OWN ID (main 12-11)
            await app.handle({"callback_id": "c",
                              "data": f"{verb}:{key}", "message_id": 70})
        await asyncio.sleep(0.05)
    raise AssertionError("task stuck on an orphaned approval: "
                         + repr(app.store.tasks()))


@pytest.mark.usefixtures("proven_sandbox")
def test_two_risky_calls_in_one_step_both_get_asked(tmp_path, monkeypatch):
    """A model can emit two risky tool calls in one turn: each is asked, in
    the model's order, and neither runs when both are denied."""
    script = _delegate() + [
        {"tool_calls": [("shell", {"command": "git push origin a"}),
                        ("shell", {"command": "git push origin b"})]},
        {"content": "Pick skip. Did not run them."}]
    app, srv = make_app(tmp_path, script)
    ordered_workers(app)
    events = _watch(app, monkeypatch)

    run(asyncio.wait_for(_drive(app, events, "deny"), 60))
    asked = [e[1] for e in events if e[0] == "ask"]
    cards = [e for e in events if e[0] == "card"]
    ran = [e[1] for e in events if e[0] == "run"]
    assert asked == ["git push origin a", "git push origin b"], asked
    assert len(cards) == 2, cards
    assert ran == [], ran
    assert app.store.tasks()[0]["status"] != "running"
    srv.stop()


@pytest.mark.usefixtures("proven_sandbox")
def test_two_risky_calls_each_run_only_after_its_own_approval(tmp_path,
                                                              monkeypatch):
    """The approve path: the second command may not start while the first
    card is still the one being answered, and each command runs once, after
    its own card."""
    script = _delegate() + [
        {"tool_calls": [("shell", {"command": "git push origin a"}),
                        ("shell", {"command": "git push origin b"})]},
        {"content": "Pick both. Ran them."}]
    app, srv = make_app(tmp_path, script)
    ordered_workers(app)
    events = _watch(app, monkeypatch)

    run(asyncio.wait_for(_drive(app, events, "approve"), 60))
    shape = [(e[0], e[1] if e[0] in ("ask", "run") else "") for e in events]
    asks = [e[1] for e in events if e[0] == "ask"]
    ran = [e[1] for e in events if e[0] == "run"]
    cards = [e[1] for e in events if e[0] == "card"]
    assert asks == ["git push origin a", "git push origin b"], asks
    assert len(cards) == 2, cards
    assert ran == ["git push origin a", "git push origin b"], ran
    # a run sits after a CARD THAT SHOWED THAT COMMAND, not merely after an
    # ask: an ask that returns granted without sending anything is the
    # second call running unasked, and counting asks cannot see it
    for i, e in enumerate(events):
        if e[0] == "run":
            shown = [c[1] for c in events[:i] if c[0] == "card"]
            assert any(e[1] in c for c in shown), (e, shape)
    srv.stop()


def test_a_command_out_of_reach_gets_no_card(tmp_path, monkeypatch):
    """The shape the old test leaned on without saying so: a command that
    names a path outside the shell's own space is refused before any card.
    No card, no run, and the task still ends."""
    marker = tmp_path / "ran.txt"
    script = _delegate() + [
        {"tool_calls": [("shell",
                         {"command": f"git push origin b; touch {marker}"})]},
        {"content": "Pick skip. Did not run it."}]
    app, srv = make_app(tmp_path, script)
    ordered_workers(app)
    events = _watch(app, monkeypatch)

    run(asyncio.wait_for(_drive(app, events, "deny"), 60))
    assert [e for e in events if e[0] == "card"] == [], events
    assert [e for e in events if e[0] == "run"] == [], events
    assert not marker.exists()
    assert app.store.tasks()[0]["status"] != "running"
    srv.stop()
