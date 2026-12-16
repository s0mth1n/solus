"""/unschedule says whether it changed anything (12-16).

The store's UPDATE matched a row whether or not the job was still active,
so a job that had already stopped - cancelled once, or paused by the daily
fire cap - was told "Schedule 3 cancelled." for a cancellation that never
happened. A confirmation for something that did not happen is worse than no
confirmation: he stops looking for the thing that is still running.

Two witnesses found this independently, the command audit and the gate.
"""
import os

import pytest
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus.store import Store
from test_core import make_app, run


pytestmark = pytest.mark.greencheck_targets('solus/agent.py', 'solus/store.py')

def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_an_active_job_is_cancelled_and_says_so(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        run(app._command(f"/unschedule {sid}", {"message_id": 1}))
        assert _said(app) == f"Schedule {sid} cancelled."
        assert app.store.schedule_get(sid)["active"] == 0
    finally:
        srv.stop()


def test_a_job_that_already_stopped_is_not_reported_as_cancelled(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        app.store.schedule_set_active(sid, False)     # paused, not cancelled
        run(app._command(f"/unschedule {sid}", {"message_id": 1}))
        said = _said(app)
        assert said == f"Schedule {sid} was already stopped. Nothing changed."
        assert "cancelled" not in said, said
    finally:
        srv.stop()


def test_a_second_unschedule_does_not_confirm_again(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 600, "check the train")
        run(app._command(f"/unschedule {sid}", {"message_id": 1}))
        assert _said(app) == f"Schedule {sid} cancelled."
        run(app._command(f"/unschedule {sid}", {"message_id": 2}))
        assert _said(app) == (f"Schedule {sid} was already stopped. "
                              "Nothing changed.")
    finally:
        srv.stop()


def test_a_job_paused_at_the_fire_cap_is_not_reported_as_cancelled(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(1800, time.time() + 60, "check the train")
        cap = type(app.store).DAILY_FIRE_CAP
        type(app.store).DAILY_FIRE_CAP = 1
        try:
            app.store.schedule_fired(sid, 1800)
            assert app.store.schedule_fired(sid, 1800) is False
        finally:
            type(app.store).DAILY_FIRE_CAP = cap
        run(app._command(f"/unschedule {sid}", {"message_id": 1}))
        assert "cancelled" not in _said(app), _said(app)
    finally:
        srv.stop()


def test_an_unknown_id_says_there_is_no_such_schedule(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/unschedule 99", {"message_id": 1}))
        assert _said(app) == "No schedule 99."
    finally:
        srv.stop()


def test_cancel_reports_whether_it_changed_anything(tmp_path):
    st = Store(str(tmp_path))
    sid = st.schedule_add(1800, time.time() + 600, "check the train")
    assert st.schedule_cancel(sid) is True
    assert st.schedule_cancel(sid) is False
    assert st.schedule_get(sid)["active"] == 0
