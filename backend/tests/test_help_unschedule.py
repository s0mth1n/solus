"""/unschedule cancels a job, and the catalog says cancel (12-16).

The command deactivates the job: it stops firing, it leaves /schedules, and
its row and run history stay in the store, which is what answers "what did it
do before I stopped it". The catalog line promised "Delete a scheduled job",
which is the one thing the handler does not do - the real delete is
manage_schedule's, and that tool keeps its own wording.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests.test_core import make_app, run


def _app(tmp_path):
    app, _srv = make_app(tmp_path, [])
    said = []

    async def _say(text, *a, **k):
        said.append(text)

    app._say = _say
    return app, said


def _summary(app, name):
    return {c["name"]: c["summary"]
            for c in app._commands()["commands"]}[name]


def test_unschedule_stops_the_job_and_keeps_its_row(tmp_path):
    app, said = _app(tmp_path)
    sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
    app.store.schedule_run_add(sid, "ok")
    assert run(app._command(f"/unschedule {sid}",
                            {"message_id": 1})) is True
    assert said[-1] == f"Schedule {sid} cancelled."
    assert app.store.schedules() == []            # gone from the listing
    assert app.store.schedule_get(sid)["active"] == 0    # kept, not deleted
    assert [r["status"] for r in app.store.schedule_runs(sid, 5)] == ["ok"]


def test_the_catalog_line_names_what_the_handler_does(tmp_path):
    app, _said = _app(tmp_path)
    summary = _summary(app, "/unschedule")
    assert "cancel" in summary.lower()
    assert "delete" not in summary.lower()
