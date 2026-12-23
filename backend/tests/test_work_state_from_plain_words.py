"""Work state in plain words, with no command anywhere in the turn (12-21).

Part A of the no-commands work (docs/plans/no-commands.md step 1): every
control in agent.COMMANDS needs a plain message that reaches the same code.
The readouts - status, ps, tasks, board, history, wyd, runs, schedules,
watches, deliveries, incidents, usage, why, audit, model, context - are reads,
so their plain path is the front model calling tools.work_state(kind), and the
answer is the readout the command of that name gave him.

What is pinned here, for two ordinary phrasings per readout:
- a real app.handle turn, with the front offered the tool;
- the model is handed the readout, and he is answered;
- the command dispatcher is never entered (the spy on Stick._command), which
  is the rule the whole six-part change is built on;
- the readouts write nothing: no task row, no run row, no delivery state
  change, no acknowledgement, no incident change;
- the aliases converge (ctx is context, kanban is board) and an unknown kind
  or a missing job id is said plainly rather than guessed.

Every test is offline: the model is the suite's scripted mock, so no provider,
no network and no credential is touched.
"""
import asyncio
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402

from stick import groups  # noqa: E402
from stick import tools as T  # noqa: E402
from stick.agent import Stick  # noqa: E402


def run(c):
    return asyncio.run(c)


TITLE = "PDF comparing Restic and Borg"


def _texts(app):
    return [str(b) for k, b in app.tg.sent if k == "text"]


def _offered(srv, n=0):
    body = srv.requests[n] if len(srv.requests) > n else {}
    return {t["function"]["name"] for t in (body.get("tools") or [])}


def _tool_text(srv):
    """What the model was handed back for the tool call it made."""
    for body in srv.requests:
        for m in body.get("messages") or []:
            if m.get("role") == "tool":
                return str(m.get("content") or "")
    return ""


def _seed(app):
    """One row of each kind, and no RUNNING task.

    A running task changes what a plain message means - it may be read as a
    correction and folded into the task (test_a_plain_message_while_work_runs)
    - so the handle-path cases start from a quiet box and the running-task
    readouts are pinned directly against the tool below.
    """
    app.store.task_create("A job that already finished", "brief")
    app.store.db.execute(
        "UPDATE tasks SET status='done', finished=? WHERE title=?",
        (time.time(), "A job that already finished"))
    app.store.db.commit()
    sid = app.store.schedule_add(3600, time.time() + 600, "the morning check")
    app.store.schedule_run_add(sid, "ok", "nothing new", 1200)
    app.store.watch_add("https://example.com/price", "changed", None, 1800,
                        time.time() + 60)
    app.store.incident_open(sid, "telegram 502 while firing")
    app.store.audit_add("owner", "tools.policy changed")
    app.store.delivery_add("telegram", "text", "the answer to his question")
    return sid


def _ctx(app):
    return T.ToolContext(app.cfg, app.store)


def _counts(app):
    """Every table a readout could write to, counted."""
    out = {}
    for t in ("tasks", "task_notes", "schedules", "schedule_runs", "watches",
              "schedule_incidents", "audit", "delivery", "reminders"):
        try:
            out[t] = app.store.db.execute(
                f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except Exception:      # noqa: BLE001 - a table this build lacks
            out[t] = None
    return out


@pytest.fixture
def command_spy(monkeypatch):
    """The guard: a plain turn must never enter the command dispatcher."""
    seen = []

    async def spy(self, text, item):
        seen.append(text)
        return False

    monkeypatch.setattr(Stick, "_command", spy)
    return seen


#: (kind, a phrasing, a second phrasing, a fragment of that readout)
CASES = [
    ("status", "how are you doing right now",
     "are you up and running", "up "),
    ("ps", "what background processes are running",
     "any background jobs still going", "Nothing has been started"),
    ("tasks", "what tasks are running",
     "anything running right now", "Nothing running."),
    ("history", "what did you finish today",
     "show me your recent tasks", "A job that already finished"),
    ("board", "show me the task board",
     "where does everything stand on the board", "Board:"),
    # not "what are you doing": that phrasing is already read before the model
    # (_STATUS_PLAIN), which is the better path where it exists - the tool is
    # for the phrasings no matcher anticipated
    ("wyd", "tell me what you're busy with",
     "what are you busy with right now", "Idle, just chatting with you."),
    ("runs", "how did the last runs of the morning check go",
     "show me the recent runs of the morning check", "nothing new"),
    # not "show me my scheduled jobs": _SET_ASK already answers that one
    # locally, with the reminder table too
    ("schedules", "which jobs have you got lined up",
     "give me the list of scheduled jobs", "the morning check"),
    ("watches", "what are you watching",
     "what pages are you keeping an eye on", "example.com/price"),
    ("deliveries", "what messages failed to send",
     "show me the delivery log", "the answer to his question"),
    ("incidents", "are any scheduled jobs failing",
     "any open incidents", "telegram 502"),
    ("usage", "how many tokens have you used today",
     "what have I spent on calls today", "Today:"),
    ("why", "why did my last message go out",
     "how come the last message went out", "Nothing here is guessed"),
    ("audit", "show me the audit log",
     "what is in the audit trail", "tools.policy changed"),
    ("model", "which model are you running",
     "what is the provider status", "p1: ready (m1)"),
    ("context", "how full is your context",
     "what will the next turn carry", "prompt is about"),
]


@pytest.mark.parametrize("kind,first,second,fragment", CASES)
def test_a_readout_reaches_him_from_plain_words(
        tmp_path, kind, first, second, fragment, command_spy):
    for i, words in enumerate((first, second)):
        mid = 100 + i
        app, srv = make_app(tmp_path / f"{kind}{i}", {"front": {mid: [
            {"tool_calls": [("work_state", {"kind": kind})]},
            {"content": "Here it is."},
            {"content": "Here it is."}]}})
        try:
            sid = _seed(app)
            # the id the model would have read off a schedules readout
            srv.script["front"][mid][0] = {"tool_calls": [
                ("work_state", {"kind": kind, "id": str(sid)})]}
            run(app.handle({"text": words, "message_id": mid}))
            if srv.requests:
                assert "work_state" in _offered(srv), (
                    f"the front was not offered work_state on a plain turn: "
                    f"{sorted(_offered(srv))}")
                got = _tool_text(srv)
            else:
                # TWO OF THESE ARE ANSWERED BEFORE THE MODEL (F, 12-21):
                # usage and context are local reads, so their words reach
                # agent._USAGE_PLAIN / _CONTEXT_PLAIN instead of a tool call.
                # The answer is the same sentence by another route - measured
                # side by side against main, identical apart from the live
                # token count - so what this asserts is the answer, not the
                # route. A skip for any other reason still fails here,
                # because the fragment has to be in the reply.
                _said = _texts(app)
                assert _said and _said[-1].strip(), (
                    f'"{words}" was answered by nothing at all')
                got = _said[-1]
            assert fragment in got, (f'"{words}" reached {kind} but the '
                                     f"readout did not: {got!r}")
            assert _texts(app), (f'"{words}" was never answered: '
                                 f"{app.tg.sent}")
        finally:
            srv.stop()
    assert command_spy == [], (
        f"a plain turn entered the command dispatcher: {command_spy}")


def test_a_topic_watch_is_listed_with_the_page_ones(tmp_path, command_spy):
    """A watch row is a page (kind=url) or a search topic (kind=topic, stored
    with no url), and the readout lists both.

    test_help_watches.py pinned this against /watches until F took the command
    off the chat path. The readout is the plain door now, so the assertion
    moved with its subject rather than going with the file.
    """
    app, srv = make_app(tmp_path, {"front": [{
        "tool_calls": [("work_state", {"kind": "watches"})]},
        {"content": "Here it is."}]})
    try:
        due = time.time() + 60
        app.store.watch_add("https://example.com/prices", "changed", None,
                            3600, due)
        app.store.watch_add("", "topic", None, 3600, due, kind="topic",
                            topic="solus agent release")
        run(app.handle({"text": "what are you watching", "message_id": 1}))
        got = _tool_text(srv)
        assert "changed" in got and "topic" in got, got
        assert "solus agent release" in got, got
    finally:
        srv.stop()
    assert command_spy == [], command_spy


def test_every_kind_is_named_in_the_schema_the_model_reads():
    """A kind the description never names is a readout no plain sentence can
    reach, which is the whole point of the tool."""
    fn = next(t for t in T.FRONT_TOOLS
              if t["function"]["name"] == "work_state")["function"]
    for kind in T.WORK_STATE_KINDS:
        assert kind in fn["description"], (
            f"{kind} is not named in the work_state description: "
            f"{fn['description']}")
    assert fn["parameters"]["required"] == ["kind"]


def test_the_aliases_converge_on_one_readout(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        sid = _seed(app)
        ctx = _ctx(app)

        def read(kind):
            return run(T.run_tool("work_state", {"kind": kind, "id": str(sid)},
                                  ctx, app, origin="internal"))

        assert read("ctx") == read("context")
        assert read("kanban") == read("board")
        assert read("processes") == read("ps")
        assert read("/status") == read("status"), (
            "a leading slash is how he used to ask, and it is still the same "
            "readout")
    finally:
        srv.stop()


def test_an_unknown_kind_says_so_and_changes_nothing(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        _seed(app)
        before = _counts(app)
        out = run(T.run_tool("work_state", {"kind": "vibes"}, _ctx(app), app,
                             origin="internal"))
        assert out.startswith("error: there is no vibes readout"), out
        assert "status" in out and "context" in out, out
        assert _counts(app) == before
    finally:
        srv.stop()


def test_runs_without_an_id_asks_for_one(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        _seed(app)
        before = _counts(app)
        out = run(T.run_tool("work_state", {"kind": "runs"}, _ctx(app), app,
                             origin="internal"))
        assert out.startswith("error: which job?"), out
        assert "#<id>" in out, out
        assert _counts(app) == before
    finally:
        srv.stop()


def test_every_readout_is_read_only(tmp_path):
    """No kind writes: not a task row, not a run, not a delivery state, not an
    acknowledgement, not an incident."""
    app, srv = make_app(tmp_path, [])
    try:
        sid = _seed(app)
        ctx = _ctx(app)
        before = _counts(app)
        rows_before = [dict(r) for r in app.store.delivery_rows(limit=50)]
        for kind in T.WORK_STATE_KINDS:
            out = run(T.run_tool("work_state",
                                 {"kind": kind, "id": str(sid)},
                                 ctx, app, origin="internal"))
            assert not out.startswith("error"), f"{kind} failed: {out}"
        assert _counts(app) == before, (
            "a readout wrote a row: " + repr(_counts(app)))
        assert [dict(r) for r in app.store.delivery_rows(limit=50)] == \
            rows_before, "the delivery readout changed the delivery ledger"
    finally:
        srv.stop()


def test_the_running_task_readouts_name_the_work(tmp_path):
    """With a task actually running, the readouts that talk about it say so:
    status, tasks, wyd and the board. Pinned against the tool directly, since
    a plain message while work runs is classified before the model."""
    app, srv = make_app(tmp_path, [])
    try:
        _seed(app)
        app.store.task_create(TITLE, "brief")
        ctx = _ctx(app)

        def read(kind):
            return run(T.run_tool("work_state", {"kind": kind}, ctx, app,
                                  origin="internal"))

        assert f"running: {TITLE}" in read("status"), read("status")
        assert read("tasks") == f"running: {TITLE} (<1m)", read("tasks")
        assert read("wyd") == f"Working on: {TITLE}", read("wyd")
        assert TITLE in read("board"), read("board")
        assert f"running: {TITLE}" in read("history"), read("history")
    finally:
        srv.stop()


def test_a_group_gets_the_refusal_and_not_his_record(tmp_path):
    """His deliveries, spend and audit log are his own chat's. A member asking
    in a group gets the refusal the other private readers give."""
    app, srv = make_app(tmp_path, [])
    try:
        _seed(app)
        token = groups.set_current(55, owner=False, from_id=7)
        try:
            out = run(T.run_tool("work_state", {"kind": "deliveries"},
                                 _ctx(app), app, origin="model"))
        finally:
            groups.reset(token)
        assert out.startswith("refused:"), out
        assert "his private record" in out, out
        assert "the answer to his question" not in out
    finally:
        srv.stop()


def test_the_tool_has_a_handler_and_a_group_of_its_own():
    """A schema with nothing behind it is the fault the count test exists for,
    and the readouts are not task actions, so they are not in "tasks"."""
    assert T._IMPLS["work_state"] is T._work_state
    assert "work_state" in T.TOOLSETS["work"]
    assert "work" in T.front_default_toolsets()
    assert "work_state" in T.GROUP_PRIVATE_READERS
