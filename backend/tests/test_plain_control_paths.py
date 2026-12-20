"""The plain words for every read-only control reach that control's own code.

docs/plans/no-commands.md, step 1: "give every control a plain path. For each
entry in agent.py COMMANDS, make sure a plain message reaches the same code.
That's either the front model through a tool (tools.py) or a deterministic
matcher in `_plain_command_inner`, for controls that must never be missed.
Each one gets a test that drives app.handle with the plain words."

This file is that test for the READ-ONLY controls (group A of the slice): the
ones that only report. Nothing here changes a setting, spends anything or
destroys anything, so a plain path for one cannot surprise him, which is why
this group goes first.

Each case drives app.handle with the words a person would actually use and
asserts the same code ran as the command runs: either the command token
reaching `_command`, or the control's own helper being called where the plain
path skips the dispatcher. A case that fails is a FINDING, not a regression -
it names a control that still has no plain path.
"""
import asyncio

import pytest

from test_core import make_app, run


# (what he would say, the command it must reach, the helper the plain path may
# call instead of the dispatcher). One row per read-only control; the command
# list is agent.py's own catalog, so a control added there and left out here is
# visible by its absence from this table.
CONTROLS = [
    # the status family already has ONE matcher (_STATUS_PLAIN) and it answers
    # from _working_lines; the four controls it serves share that helper
    ("what's running", "/ps", "_working_lines"),
    ("status", "/status", "_working_lines"),
    ("what are you working on", "/tasks", "_working_lines"),
    ("show me the task board", "/board", None),
    ("my todos", "/todo", None),
    ("my projects", "/project", None),
    ("why did you send that", "/why", "why.explain"),
    ("recent tasks", "/history", None),
    ("what are you doing", "/wyd", "_working_lines"),
    ("which model are you using", "/model", None),
    ("my schedules", "/schedules", "_set_things_line"),
    ("any failures", "/incidents", None),
    ("what are you watching", "/watches", None),
    ("recent runs", "/runs", None),
    ("what did you send", "/deliveries", None),
    ("how much have you used today", "/usage", None),
    ("what do you remember about me", "/memory", None),
    ("what do you know how to do", "/skills", None),
    ("what files did I send you", "/docs", None),
    ("what backups do I have", "/backups", None),
    ("show me the audit log", "/audit", None),
    ("memory history", "/memory-log", None),
    ("turn voice off", "/voice", None),
    ("brief on", "/brief", None),
]


def _record(obj, name, calls, is_async):
    """Call the real method, and remember what it was asked for."""
    orig = getattr(obj, name)
    if not callable(orig):
        raise AssertionError(f"{name} is not a callable on {type(obj).__name__}")
    if is_async:
        async def wrapper(*a, **k):
            calls.append((name, str(a[0] if a else "")))
            return await orig(*a, **k)
    else:
        def wrapper(*a, **k):
            calls.append((name, str(a[0] if a else "")))
            return orig(*a, **k)
    setattr(obj, name, wrapper)


def _drive(tmp_path, said, helper=None):
    """His message through the real front door; returns what ran and what he was told."""
    app, srv = make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 6,
                                   "worker": []})
    app.tg.owner_id = 42
    calls = []
    _record(app, "_command", calls, is_async=True)
    if helper and "." in helper:
        # a module function the plain path calls directly (why.explain)
        import importlib
        mod_name, fn_name = helper.split(".")
        mod = importlib.import_module("solus." + mod_name)
        _record(mod, fn_name, calls, is_async=False)
    elif helper:
        _record(app, helper, calls, is_async=False)
    try:
        async def go():
            await app.handle({"text": said, "message_id": 1, "chat_id": 555})
            await asyncio.sleep(0.1)
        run(go())
    finally:
        srv.stop()
    said_back = [b for k, b in app.tg.sent if k == "text"]
    return calls, said_back


@pytest.mark.parametrize("said,want,helper", CONTROLS,
                         ids=[c[1] for c in CONTROLS])
def test_the_plain_words_reach_the_controls_own_code(tmp_path, said, want,
                                                     helper):
    calls, said_back = _drive(tmp_path, said, helper)
    # the plain words must reach the same code the command reaches: the
    # command token through the dispatcher, or the control's own helper
    reached_helper = any(name == helper for name, _ in calls) if helper else False
    if helper and "." in helper:
        reached_helper = any(name == helper.split(".")[1] for name, _ in calls)
    tokens = [text.split()[0].lower()
              for name, text in calls if name == "_command" and text.strip()]
    assert reached_helper or want in tokens, (
        f"{said!r} reached {tokens or 'no command path'}, wanted {want}; it "
        f"was answered with {said_back[-1][:120] if said_back else 'nothing'!r}. "
        f"Add a matcher for it in agent._plain_command_inner, or a tool the "
        f"front can call.")
