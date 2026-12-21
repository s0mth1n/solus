"""A duration is never printed as a zero of a bigger unit.

"0h ago" for half an hour, "every 0min" for a 30-second watch, "1 hours
ago": integer division with no remainder, printed as if the zero were the
answer. The unit has to fit what is left, so a sub-hour age reads in
minutes and a sub-minute one in seconds (main 12-16).

The pins here assert the wording, not the mechanism, because the wording
is what he reads. If a future change reintroduces the division, these go
red rather than quietly reading "0h ago" again.
"""

import time

from solus import bgjob, dates


def test_dur_never_prints_a_zero_count():
    assert dates.dur(45.3) == "45s"
    assert dates.dur(1) == "1s"
    assert dates.dur(0.2) == "1s"        # under a second is still a second
    assert dates.dur(90) == "1min"
    assert dates.dur(1800) == "30min"
    assert dates.dur(5400) == "1h"
    assert dates.dur(3 * 86400) == "3d"
    for s in (0, 0.5, 59, 60, 3599, 3600, 86399, 86400):
        assert not dates.dur(s).startswith("0"), (s, dates.dur(s))


def test_a_background_job_half_an_hour_old_reads_in_minutes():
    # the exact shape: 1800 seconds is 0 hours, and "0h ago" is a lie
    assert bgjob._ago(time.time() - 1800) == "30min ago"
    assert bgjob._ago(time.time() - 5400) == "1h ago"


def test_a_sub_minute_age_reads_in_seconds_not_a_float():
    got = bgjob._ago(time.time() - 45.3)
    assert got.endswith("s ago"), got
    assert "." not in got, got
    assert got != "0s ago", got


def test_the_apps_own_ago_reads_through_the_one_formatter():
    # THE GATE'S FIRST POINT: this hand-rolled its own division, so the app
    # said "48 hours ago" where the helper says "2d". One formatter or the
    # two disagree, and the disagreement is what he reads (main 12-16).
    from solus.agent import Solus
    now = time.time()
    assert Solus._ago(now - 45) == "45s ago"
    assert Solus._ago(now - 1800) == "30min ago"
    assert Solus._ago(now - 5400) == "1h ago"
    assert Solus._ago(now - 48 * 3600) == "2d ago"     # not "48 hours ago"


def test_the_rendered_watches_list_never_says_every_0min(tmp_path):
    # THE GATE'S SECOND POINT: asserting on the helper proves the helper, not
    # the line he reads. This drives /watches with a 30-second watch and
    # reads the text that comes back (main 12-16).
    from test_core import make_app, run, tool_text
    # F (12-21): the list he reads is the watches readout, reached from what
    # he says; the words are the ones A's plain path answers.
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("work_state", {"kind": "watches"})]},
        {"content": "?"}], "worker": []})
    try:
        app.store.watch_add("https://example.com/x", "change", None, 30,
                            time.time() + 30)
        run(app.handle({"text": "what are you watching", "message_id": 1}))
        line = tool_text(srv)
    finally:
        srv.stop()
    assert "every 0min" not in line, line
    assert "every 30s" in line, line


def test_the_rendered_schedule_list_never_says_every_0min(tmp_path):
    from test_core import make_app, run
    # F (12-21): "what have I got scheduled" is answered by the deterministic
    # schedules readout, with no model call - the same words the command gave.
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.store.schedule_add(30, time.time() + 30, "ping me")
        run(app.handle({"text": "what have I got scheduled",
                        "message_id": 1}))
        line = "\n".join(b for k, b in app.tg.sent if k == "text")
    finally:
        srv.stop()
    assert "every 0min" not in line, line
    assert "every 30s" in line, line


def test_the_rendered_watching_line_never_says_every_0min(tmp_path):
    # the status reply is where "Watching: ... every 0min" came from
    from test_core import make_app, run
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.store.watch_add("https://example.com/y", "change", None, 45,
                            time.time() + 45)
        run(app.handle({"text": "what are you working on?",
                        "message_id": 1}))
        said = [b for k, b in app.tg.sent if k == "text"]
    finally:
        srv.stop()
    line = "\n".join(said)
    assert "every 0min" not in line, line
    assert "every 45s" in line, line
