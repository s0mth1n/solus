"""One ask gets one progress line, and it is one record (main 12-17).

Live: he sent "deploy check 8b996b40" at 20:37:15. The app replied 126
"Checking that now. I'll send you the result when it's done.", then 127
"Researching that now" at 20:37:46, then 128 asking what he meant. The box's
own log says why the first two are two messages:

  task_acked {"id": 12, "mid": 194}
  kv milestone_mid:12 = "195"

progress_id is read ONCE at turn start, before _ack_task has sent the ack and
recorded its id, so the turn that sent the ack held None for the whole turn and
its first milestone took the "no progress line" branch, sent a second message
and overwrote the id with its own. The id was in the store the whole time.

Two things are pinned here: the milestone asks the record again before it
decides, and it EDITS the line he already has instead of sending a second one.
The record itself is one key, because the same fact kept as three (line, id,
name) is what could disagree in the first place.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_core import make_app, run  # noqa: E402


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    sent, edited = [], []

    async def say(text, reply_to=None, buttons=None, **kw):
        sent.append(text)
        return 900 + len(sent)

    async def edit(mid, text):
        edited.append((mid, text))

    app._say = say
    app.tg.edit_message = edit
    app._milestone_line = lambda *a, **k: "Researching that now"
    return app, srv, sent, edited


def test_the_first_milestone_says_nothing_when_the_ack_is_the_line(
        tmp_path):
    app, srv, sent, edited = _app(tmp_path)
    try:
        # the ack went out during this turn, after the turn read the record
        app._milestone_set(12, line="Checking that now",
                           name="Checking that now", mid="194")
        mid = run(app._milestone("web_search", "deploy check", None, 12))
        assert mid == 194
        assert sent == [], (
            "one ask gets one line: the ack he already has IS the progress "
            "line, so nothing new is sent")
        assert edited == [], (
            "and its words stay: the ack carries the promise he is reading, "
            "so the milestone does not rewrite it either")
    finally:
        srv.stop()


def test_with_no_ack_the_milestone_is_its_own_message(tmp_path):
    """The other direction: a task with no ack still announces itself."""
    app, srv, sent, edited = _app(tmp_path)
    try:
        mid = run(app._milestone("web_search", "deploy check", None, 12))
        assert sent == ["Researching that now"], sent
        assert edited == []
        assert app._milestone_rec(12).get("mid") == str(mid)
    finally:
        srv.stop()


def test_the_progress_line_is_one_record_not_three_keys(tmp_path):
    app, srv, sent, edited = _app(tmp_path)
    try:
        app._milestone_set(12, line="L", name="N", mid="194")
        assert app._milestone_rec(12) == {"line": "L", "name": "N",
                                          "mid": "194"}
        raw = app.store.kv_get("milestone_rec:12")
        assert json.loads(raw)["mid"] == "194"
        # the three old keys are gone: one fact, one record
        assert not app.store.kv_get("milestone_mid:12")
        assert not app.store.kv_get("milestone:12")
        assert not app.store.kv_get("milestone_name:12")
    finally:
        srv.stop()
