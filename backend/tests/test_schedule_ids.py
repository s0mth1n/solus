"""The id the listing prints is the id the other commands take (12-16).

/schedules, /runs and /unschedule are one surface: the listing names a job,
and the other two take that name back. The outgoing id scrubber - which
exists so internal bookkeeping never reaches him - ate it, so the listing
printed rows with no handle at all, an empty /runs answered "No runs
recorded for." with the id removed from the middle of its own sentence, and
the '#id' form a person copies out of the listing fell through the int()
parse to the usage line.

These tests read the text a person gets (FakeTG, not a stubbed _say): the
claim is about what reaches him, not about which guard ran.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick import outgoing
from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_schedules_prints_the_id_the_other_commands_take(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        run(app._command("/schedules", {"message_id": 1}))
        said = _said(app)
        assert f"#{sid}" in said, said
        assert "check the train" in said, said
    finally:
        srv.stop()


def test_an_empty_runs_reply_names_the_schedule(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        run(app._command(f"/runs {sid}", {"message_id": 1}))
        assert _said(app) == f"No runs recorded for #{sid}."
    finally:
        srv.stop()


def test_runs_takes_the_hash_form_the_listing_prints(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        app.store.schedule_run_add(sid, "ok")
        run(app._command(f"/runs #{sid}", {"message_id": 1}))
        said = _said(app)
        assert said != "Usage: /runs <schedule id>", said
        assert "ok" in said, said
    finally:
        srv.stop()


def test_unschedule_takes_the_hash_form_the_listing_prints(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        assert run(app._command(f"/unschedule #{sid}",
                                {"message_id": 1})) is True
        assert _said(app) == f"Schedule {sid} cancelled."
        assert app.store.schedule_get(sid)["active"] == 0
    finally:
        srv.stop()


def test_a_command_without_an_id_still_gets_the_usage_line(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/runs", {"message_id": 1}))
        assert _said(app) == "Usage: /runs <schedule id>"
        run(app._command("/runs check", {"message_id": 2}))
        assert _said(app) == "Usage: /runs <schedule id>"
    finally:
        srv.stop()


def test_an_id_nobody_marked_is_still_scrubbed():
    """The mechanism is a marked span, not a loosened scrubber: the same
    text keeps its handle and loses the bookkeeping id beside it."""
    ctx = outgoing.Ctx(verbatim=["#2"])
    out, _changed = outgoing.apply("job #2 done, task #34 still running", ctx)
    assert out == "job #2 done, your task still running"
