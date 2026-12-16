"""Row 8: goals are reachable from chat.

The goals subsystem already ran - its own passes, a heartbeat revisit and an
app API - and there was no way to set, see or stop a goal from a message. This
is the front door to that mechanism, not a second one (12-16).
"""

from test_core import make_app, run


def _replies(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_goal_is_set_from_chat_and_named_back(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        run(app.handle({"text": "/goal keep the pune trip under 20k",
                        "message_id": 1}))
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
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.goals.add("learn to sail")
        run(app.handle({"text": "/goal", "message_id": 1}))
        said = _replies(app)
        assert any("learn to sail" in t for t in said), said
    finally:
        srv.stop()


def test_no_goals_says_so_instead_of_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        run(app.handle({"text": "/goal", "message_id": 1}))
        said = _replies(app)
        assert any("No goals set" in t for t in said), said
    finally:
        srv.stop()


def test_a_goal_can_be_stopped_and_an_unknown_one_is_not_invented(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        g = app.goals.add("write the thing")
        run(app.handle({"text": f"/goal stop {g['id']}", "message_id": 1}))
        said = _replies(app)
        assert any(t.startswith(f"Stopped goal {g['id']}") for t in said), said
        assert app.goals.get(g["id"])["status"] == "stopped"
        run(app.handle({"text": "/goal stop 999", "message_id": 2}))
        said = _replies(app)
        assert any("There is no goal 999" in t for t in said), said
    finally:
        srv.stop()


def test_a_goal_that_cannot_be_set_says_why(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        run(app.handle({"text": "/goal " + "x" * 600, "message_id": 1}))
        said = _replies(app)
        assert any("can't set that as a goal" in t for t in said), said
        assert app.goals.list()["goals"] == []
    finally:
        srv.stop()


def test_help_lists_the_goal_command(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        run(app.handle({"text": "/help", "message_id": 1}))
        assert "/goal" in " ".join(_replies(app))
    finally:
        srv.stop()
