"""The pause reason is read back, not just stored (12-16).

/pause writes {"reason": ..., "since": ...} to the stop flag and nothing
read it: he could say why he stopped automatic work and then never see it
again, and /status on a paused box said everything was fine. A field that
accepts input and hides it is worse than not asking.

/resume reports what it was paused for, and /status leads with the pause and
its reason - a paused box is not an idle one, and the difference is the
reason he gave.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_status_shows_the_reason_he_paused_for(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/pause testing the box", {"message_id": 1}))
        run(app._command("/status", {"message_id": 2}))
        said = _said(app)
        assert "paused" in said, said
        assert "testing the box" in said, said
    finally:
        srv.stop()


def test_resume_reports_what_it_was_paused_for(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/pause testing the box", {"message_id": 1}))
        run(app._command("/resume", {"message_id": 2}))
        said = _said(app)
        assert said.startswith("Back on."), said
        assert "testing the box" in said, said
        assert not app.paused
    finally:
        srv.stop()


def test_a_pause_with_no_reason_still_says_it_is_paused(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/pause", {"message_id": 1}))
        run(app._command("/status", {"message_id": 2}))
        said = _said(app)
        assert "paused" in said and ":" not in said.split("paused", 1)[1][:2], \
            said
        run(app._command("/resume", {"message_id": 3}))
        assert _said(app) == "Back on."
    finally:
        srv.stop()


def test_status_on_a_running_box_says_nothing_about_pausing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/status", {"message_id": 1}))
        assert "paused" not in _said(app)
    finally:
        srv.stop()


def test_a_corrupt_stop_flag_is_still_a_pause_and_does_not_crash(tmp_path):
    app, srv = _app(tmp_path)
    try:
        with open(app._estop_path, "w", encoding="utf-8") as f:
            f.write("{not json")
        assert app.paused is True
        run(app._command("/status", {"message_id": 1}))
        assert "paused" in _said(app)
        run(app._command("/resume", {"message_id": 2}))
        assert _said(app) == "Back on."
    finally:
        srv.stop()
