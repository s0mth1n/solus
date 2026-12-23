"""The prune's last run is read, and said against when it should have run.

The nightly job recorded the date it pruned and nothing read it, so the only
way to answer "did last night's prune happen" was to open the store - and its
failure mode is silent: the store grows and no line says why.

A date alone does not answer it either, so /status compares it with the
schedule and says when it is late.
"""
import os

import pytest
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run


pytestmark = pytest.mark.greencheck_targets('stick/agent.py')

def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_status_reports_last_nights_prune(tmp_path):
    app, srv = _app(tmp_path)
    try:
        today = time.strftime("%Y-%m-%d")
        app.store.kv_set("last_prune", today)
        run(app._command("/status", {"message_id": 1}))
        said = _said(app)
        assert f"prune: last ran {today}" in said, said
        assert "has not run" not in said, said
    finally:
        srv.stop()


def test_a_prune_that_stopped_days_ago_says_so(tmp_path):
    app, srv = _app(tmp_path)
    try:
        # FOUR DAYS BY HIS CLOCK, NOT THE PROCESS'S (12-21). time.localtime is
        # the process zone, and the answer this asserts is counted in the
        # configured one, so on a UTC runner the two disagree after midnight
        # IST and the date landed a day early. Same class of bug as the code
        # this tests: two clocks, one answer.
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        four_days = (datetime.now(ZoneInfo(app.cfg.timezone))
                     - timedelta(days=4)).date().isoformat()
        app.store.kv_set("last_prune", four_days)
        run(app._command("/status", {"message_id": 1}))
        said = _said(app)
        assert "4 days ago" in said, said
        assert "has not run since" in said, said
    finally:
        srv.stop()


def test_a_box_that_never_pruned_says_so_rather_than_nothing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        assert app.prune_line() == "prune: no run recorded"
    finally:
        srv.stop()


def test_an_unreadable_record_is_named_not_guessed(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.kv_set("last_prune", "last tuesday")
        assert app.prune_line().startswith("prune: last run unreadable")
    finally:
        srv.stop()


def test_a_prune_switched_off_says_off_and_nothing_else(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.cfg.nightly_hour = -1
        app.store.kv_set("last_prune", "2026-12-01")
        assert app.prune_line() == "prune: off"
        app.store.kv_set("last_prune", "")
        assert app.prune_line() == "prune: off"
        run(app._command("/status", {"message_id": 1}))
        said = _said(app)
        assert "prune: off" in said, said
        assert "has not run" not in said and "no run recorded" not in said, said
    finally:
        srv.stop()
