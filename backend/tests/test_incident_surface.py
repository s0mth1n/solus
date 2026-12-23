"""The incident list he can see (row 41's second half).

A ledger nobody can read is a record that cannot be acted on. The surface is
one command and one digest line, and the digest line exists only when there is
something to say.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stick import incidents  # noqa: E402
from test_core import make_app, run  # noqa: E402


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    app.said = []

    async def say(text, **kw):
        app.said.append(text)
        return True
    app._say = say
    app.trace = lambda *a, **k: None
    return app, srv


def _fail(app, sid, error="timed out after 12s"):
    return app.store.incident_open(sid, error)[0]


def _job(app, text="check the boiler"):
    return app.store.schedule_add(3600, time.time() + 60, text)


def test_the_command_lists_what_is_open_with_type_age_and_state(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = _job(app)
        iid = _fail(app, sid)
        run(app._command("/incidents", {"text": "/incidents", "message_id": 1}))
        out = app.said[-1]
        assert f"#{iid}" in out and "timeout" in out, out
        assert "last seen" in out and "open" in out, out
        assert "check the boiler" in out, out
    finally:
        srv.stop()


def test_nothing_open_says_so_in_one_line(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._command("/incidents", {"text": "/incidents", "message_id": 1}))
        assert app.said == ["No open incidents."], app.said
    finally:
        srv.stop()


def test_acknowledging_takes_it_off_the_list_and_keeps_it_quiet(tmp_path):
    app, srv = _app(tmp_path)
    try:
        sid = _job(app)
        iid = _fail(app, sid)
        _ack = f"/incidents ack {iid}"
        run(app._command(_ack, {"text": _ack, "message_id": 1}))
        assert "Acknowledged incident" in app.said[-1], app.said
        run(app._command("/incidents", {"text": "/incidents", "message_id": 2}))
        assert app.said[-1] == "No open incidents.", app.said
        # the same failure again is a fresh open incident, not the acked one
        _same, new = app.store.incident_open(sid, "timed out after 12s")
        assert new is False
        assert app.store.incident_count_open(sid) == 0
    finally:
        srv.stop()


def test_more_than_ten_are_counted_not_dumped(tmp_path):
    app, srv = _app(tmp_path)
    try:
        for i in range(12):
            sid = _job(app, f"job {i}")
            _fail(app, sid, f"401 unauthorized for job {i}")
        out = incidents.lines(app.store, "Asia/Kolkata")
        assert len(out) == 11, out          # ten shown, one counted
        assert out[-1] == "and 2 more", out
    finally:
        srv.stop()


def test_the_digest_line_is_empty_when_nothing_is_open(tmp_path):
    app, srv = _app(tmp_path)
    try:
        assert incidents.summary(app.store) == ""
        sid = _job(app)
        _fail(app, sid)
        line = incidents.summary(app.store)
        assert "1 scheduled job failure" in line and "/incidents" in line, line
    finally:
        srv.stop()
