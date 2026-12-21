"""Row 8: goals are reachable from chat.

The goals subsystem already ran - its own passes, a heartbeat revisit and an
app API - and there was no way to set, see or stop a goal from a message. This
is the front door to that mechanism, not a second one (12-16).

F of the no-commands plan (12-21) took /goal off the chat path, and the
routes the tests take now differ by what a plain door exists for:

- reading them is his_things(kind="goal"), part B's plain path, driven through
  a real app.handle turn with the scripted model;
- setting, stopping and refusing one has no plain door at all. Part C named
  change(kind="goal"), and `change` carries only the four destructive kinds
  (unschedule, restore, memory_restore, update), so a goal's add and stop were
  never given one. These tests call the kept handler directly - which the plan
  allows for a test whose subject is the handler's own answer - and the gap is
  filed rather than papered over here.
"""

from test_core import make_app, run, tool_text


def _replies(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_goal_is_set_from_chat_and_named_back(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        # the kept handler: no plain door for adding a goal exists (see the
        # module note). The line it says still offers "/goal stop N" because
        # it is dead code chat cannot reach, and the scan in
        # tests/test_no_commands.py skips this block for that reason.
        run(app._command("/goal keep the pune trip under 20k",
                         {"message_id": 1}))
        said = _replies(app)
        line = [t for t in said if t.startswith("Goal 1 noted:")]
        assert line, said
        assert "pune trip under 20k" in line[0]
        assert "/goal stop 1" in line[0]
        rows = app.goals.list()["goals"]
        assert len(rows) == 1 and rows[0]["text"] == "keep the pune trip under 20k"
    finally:
        srv.stop()


def test_goal_on_its_own_lists_them(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("his_things", {"kind": "goal"})]},
        {"content": "Here they are."}], "worker": []})
    try:
        app.goals.add("learn to sail")
        run(app.handle({"text": "what are my goals?", "message_id": 1}))
        said = tool_text(srv)
        assert "learn to sail" in said, said
    finally:
        srv.stop()


def test_no_goals_says_so_instead_of_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("his_things", {"kind": "goal"})]},
        {"content": "Nothing set."}], "worker": []})
    try:
        run(app.handle({"text": "what are my goals?", "message_id": 1}))
        said = tool_text(srv)
        assert "No goals set" in said, said
    finally:
        srv.stop()


def test_a_goal_can_be_stopped_and_an_unknown_one_is_not_invented(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        g = app.goals.add("write the thing")
        run(app._command(f"/goal stop {g['id']}", {"message_id": 1}))
        said = _replies(app)
        assert any(t.startswith(f"Stopped goal {g['id']}") for t in said), said
        assert app.goals.get(g["id"])["status"] == "stopped"
        run(app._command("/goal stop 999", {"message_id": 2}))
        said = _replies(app)
        assert any("There is no goal 999" in t for t in said), said
    finally:
        srv.stop()


def test_a_goal_that_cannot_be_set_says_why(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        run(app._command("/goal " + "x" * 600, {"message_id": 1}))
        said = _replies(app)
        assert any("can't set that as a goal" in t for t in said), said
        assert app.goals.list()["goals"] == []
    finally:
        srv.stop()
