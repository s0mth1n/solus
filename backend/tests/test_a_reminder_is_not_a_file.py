"""A reminder is a schedule, not a file (issue #268).

Measured on the real process: "delete that reminder" was answered by the
file-delete route -

    Which reminder? I have nothing here named a reminder, so I won't guess.
    Name the file (or the folder it is in) and I'll delete just that.

- and `manage_schedule` never ran, with no card raised. So an ask to delete a
reminder was read as a file delete, and he was told his reminder does not
exist when it does.

"reminders" sits in the referent guard's noun list (`_REFERENT_HEAD`) as a
kind of FILE, which is how the ask reached the filesystem lane at all. The
noun list is not wrong - a file may be called a reminder - the ASK decides,
and an ask naming a schedule row belongs to the schedule path.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solus import agent as A  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _app(tmp_path, script=None):
    return make_app(tmp_path, script or {"front": [{"content": "ok"}] * 4})


def test_the_file_delete_route_does_not_answer_a_reminder_ask(tmp_path):
    """The route itself, without a model in the way: it must not handle it,
    and it must not say the sentence that tells him his reminder is missing."""
    app, srv = _app(tmp_path)
    try:
        handled = run(app._delete_referent("delete that reminder",
                                           {"message_id": 7}))
        assert handled is False, "the file-delete route took a reminder ask"
        said = [b for k, b in app.tg.sent if k == "text"]
        assert not said, said
    finally:
        srv.stop()


def test_a_reminder_ask_is_answered_by_the_schedule_path(tmp_path):
    """End to end, through the real front door: the schedule lane answers it
    and the file lane's "nothing here named a reminder" line is never what he
    reads. With one live reminder the schedule lane cancels it by name, which
    is the answer this ask has always deserved."""
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(7200, time.time() + 3600,
                                     "check the water filter",
                                     creator="owner")
        run(app.handle({"text": "delete that reminder", "message_id": 11}))
        said = " ".join(b for k, b in app.tg.sent if k == "text")
        assert "I have nothing here named a reminder" not in said, said
        assert "Name the file" not in said, said
        assert "water filter" in said, said
        row = app.store.schedule_get(sid)
        assert row is None or not row["active"], row
    finally:
        srv.stop()


def test_a_file_named_after_a_schedule_is_not_taken_by_this_route(tmp_path):
    """The regression the review reported, checked rather than assumed.

    A file whose name carries a schedule word - reminder.txt, the reminder
    file, the alarm spreadsheet, schedules.csv - never forms a phrase here:
    the extension, the path or the file kind makes the ask name its own
    object, so _referent_head_phrase returns "" and this route declines it
    BEFORE the schedule guard is consulted. The file tools answer those asks,
    as they did before #268. Pinned so nobody widens the guard for a case it
    never sees, and so a future change that does start matching them has to
    face this test.
    """
    app, srv = _app(tmp_path)
    try:
        for ask in ("delete reminder.txt", "delete the reminder file",
                    "delete the alarm spreadsheet", "delete schedules.csv",
                    "delete notes/reminder"):
            assert A._referent_head_phrase(ask) == "", ask
            assert run(app._delete_referent(ask, {"message_id": 8})) is False, ask
    finally:
        srv.stop()
