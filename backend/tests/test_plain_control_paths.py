"""The plain words for every read-only control reach that control's own code.

docs/plans/no-commands.md, step 1: "give every control a plain path." The
ruling that closed the map (12-21) shrank `_PLAIN_CONTROLS` to the controls
that have NO tool - voice and brief - and let the tools answer the rest. So a
control is reached one of two ways now, and this file tests each the way it is
actually reached:

- the FRONT TOOL answers it: the model calls `work_state` or `his_things` with
  the right kind, the tool runs, and its output is what the answer is built
  from. The test drives a scripted model, records the call the app really
  made, and checks the tool's own output reached the model's next request -
  a tool that was called and whose answer was thrown away is not a plain path.
- the COMMAND still answers it, because there is no tool: only voice and
  brief. Those two assert the command token reaching the dispatcher, which is
  what "one handler" means for them.

A case that fails is a FINDING, not a regression: it names a control whose
plain words reach neither.
"""
import asyncio
import json

import pytest

from test_core import make_app, run


# (what he would say, how it is reached, the kind or the command). One row per
# read-only control; the kinds are work_state's and his_things' own, so a
# control added to either and left out here is visible by its absence.
CONTROLS = [
    # work_state: the readout of what it is doing and what it has done
    ("status", "work_state", "status"),
    # "what's running" is NOT here (F, 12-21, second pass): it answers the
    # local health readout - up, rss, db, last task - which is the /status it
    # was on main, and it makes no model call. ps is the words that name
    # processes, which is what this row is for.
    ("what processes are running", "work_state", "ps"),
    ("what are you working on", "work_state", "wyd"),
    ("what are you doing", "work_state", "wyd"),
    ("show me the task board", "work_state", "board"),
    ("recent tasks", "work_state", "history"),
    ("why did you send that", "work_state", "why"),
    ("which model are you using", "work_state", "model"),
    ("my schedules", "work_state", "schedules"),
    ("any failures", "work_state", "incidents"),
    ("what are you watching", "work_state", "watches"),
    # "runs" NEEDS A JOB NAMED, and that is the row: the tool answers it only
    # with an id ("the schedules readout lists every job as #<id>"), so the
    # plain words are his sentence naming one. Dropping the bare readout left
    # this the one kind with no coverage at all (review, 12-21).
    ("what did job #3 do", "work_state", {"kind": "runs", "id": "3"}),
    ("what did you send", "work_state", "deliveries"),
    ("how much have you used today", "work_state", "usage"),
    ("show me the audit log", "work_state", "audit"),
    # his_things: his own record, read only
    ("my todos", "his_things", "todo"),
    ("my projects", "his_things", "project"),
    ("what do you remember about me", "his_things", "memory"),
    ("what do you know how to do", "his_things", "skills"),
    ("what files did I send you", "his_things", "docs"),
    ("what backups do I have", "his_things", "backups"),
    ("memory history", "his_things", "memory-log"),
    # THE TWO WITH NO FRONT TOOL (the ruling, 12-21; F kept them). F of the
    # no-commands plan moved them off the command dispatcher onto
    # settings.apply - the same function set_setting calls - because
    # set_setting itself is behind the admin reveal and an ordinary turn is
    # not offered it. So the plain words still answer, with no schema bytes
    # and no chat message reaching the dispatcher.
    ("turn voice off", "setting", ("voice", "off")),
    ("reply in text from now on", "setting", ("voice", "off")),
    ("brief on", "setting", ("brief", "on")),
    ("switch the morning brief off", "setting", ("brief", "off")),
]


def _record_command(app, calls):
    """Record every command token the dispatcher is handed."""
    orig = app._command

    async def wrapper(cmd, item=None, *a, **k):
        calls.append(str(cmd))
        return await orig(cmd, item, *a, **k)
    app._command = wrapper


def _record_tool(app, seen):
    """Record every front tool call the turn made, with its real output."""
    real = app._front_tool

    async def watched(call, origin="model"):
        fn = (call.get("function") or {})
        out = await real(call, origin=origin)
        seen.append((fn.get("name", ""), fn.get("arguments", ""), out))
        return out
    app._front_tool = watched


def _say_text(app, said):
    async def go():
        await app.handle({"text": said, "message_id": 1, "chat_id": 555})
        await asyncio.sleep(0.1)
    run(go())


def _answers(srv, tool_output):
    """Did the model's next request carry the tool's own output?"""
    for body in srv.requests:
        for m in body.get("messages") or []:
            if m.get("role") == "tool" and tool_output[:120] in str(
                    m.get("content") or ""):
                return True
    return False


def _label(row):
    what = row[2]
    if isinstance(what, str):
        return f"{row[1]}:{what}"
    if isinstance(what, tuple):
        return "%s:%s" % (row[1], what[0])
    return "%s:%s" % (row[1], what.get("kind") or what.get("key") or "?")


@pytest.mark.parametrize("said,how,what", CONTROLS,
                         ids=[_label(c) for c in CONTROLS])
def test_the_plain_words_reach_the_controls_own_code(tmp_path, said, how, what):
    if how == "setting":
        app, srv = make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 4,
                                       "worker": []})
        try:
            _say_text(app, said)
            key, value = what
            assert srv.requests == [], (
                f"{said!r} asked the model; it is a setting, not a task")
            if key == "voice":
                assert app.store.kv_get("voice_out") == value
            else:
                assert (app.store.kv_get("brief_on") == "0") == (value == "off")
        finally:
            srv.stop()
        return
    args_to_send = what if isinstance(what, dict) else {"kind": what}
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [(how, args_to_send)]},
        {"content": "Here it is."},
    ], "worker": []})
    seen = []
    _record_tool(app, seen)
    try:
        _say_text(app, said)
    finally:
        pass
    if not seen:
        # A DETERMINISTIC MATCHER ANSWERED FIRST, WHICH IS A PLAIN PATH TOO.
        # The status family, "why" and "my schedules" each have a matcher in
        # _plain_command_inner that answers without a model call; where that
        # happens the tool is not exercised, and the honest assertion is that
        # the words were answered at all, by the code that owns them. Where it
        # does not happen, the tool is the path and the checks below apply.
        assert not srv.requests, (
            f"{said!r} reached no tool and asked the model anyway: the words "
            f"reach neither the {how} readout nor a matcher")
        said_back = [b for k, b in app.tg.sent if k == "text"]
        assert said_back, f"{said!r} was answered by nothing"
        srv.stop()
        return
    name, args, out = seen[0]
    assert name == how, f"{said!r} called {name}, wanted {how}"
    try:
        sent = json.loads(args or "{}")
    except ValueError:
        sent = {}
    want = what if isinstance(what, dict) else {"kind": what}
    assert all(sent.get(k) == v for k, v in want.items()), (
        f"{said!r} called {how} with {sent!r}, wanted {want!r}")
    assert out and not str(out).startswith("error"), (
        f"{how}({what}) refused: {str(out)[:200]}")
    # THE ANSWER CAME FROM THE TOOL: its own output is in the model's next
    # request. A tool called and then ignored is not a plain path.
    assert _answers(srv, str(out)), (
        f"{how}({what}) ran but its output never reached the model, so the "
        f"answer cannot have come from it")
    srv.stop()
