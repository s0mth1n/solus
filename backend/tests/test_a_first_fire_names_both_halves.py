"""A first fire names both halves, so no half can be lost on the way out.

Measured by acceptance on a cleared store, with the row correct: the reply
said "Set for 12:30 PM every day, first firing today at noon" about a row
that says cron 30 12 * * *. The parser is right and the row is right. The
tool result the model read was a bare 24-hour "12:30" - the owner's rule
decides how a reply says a time, and the model, asked to speak in his
12-hour format, converted it and wrote noon.

So the tool result carries both halves: the 24-hour value and the 12-hour
one. Nothing has to be converted, under either rule, and the one-shot path
is pinned too because it shares the same string.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    return app, srv


def test_a_cron_first_fire_carries_the_meridiem(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every day at 12:30 pm", "check the kettle")
    finally:
        srv.stop()
    assert "cron 30 12 * * *" in out, out
    assert "12:30 (12:30 PM)" in out, out
    assert "noon" not in out, out


def test_a_one_shot_first_fire_carries_the_meridiem(tmp_path):
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("tomorrow at 12:30 pm", "call the bank")
    finally:
        srv.stop()
    assert "(once)" in out, out
    assert "12:30 (12:30 PM)" in out, out


def test_a_midnight_first_fire_is_not_read_as_noon(tmp_path):
    """The row says 30 0 * * *: half past midnight, which a bare "00:30" and
    a bare "12:30 AM" both leave open to a wrong half in a spoken sentence."""
    app, srv = _app(tmp_path)
    try:
        out = app.schedule_from_text("every day at 12:30 am", "check the kettle")
    finally:
        srv.stop()
    assert "cron 30 0 * * *" in out, out
    assert "00:30 (12:30 AM)" in out, out


def test_a_replaced_job_names_the_old_time_in_both_halves(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.schedule_from_text("tomorrow at 12:30 pm", "call the bank")
        out = app.schedule_from_text("tomorrow at 1:30 pm", "call the bank")
    finally:
        srv.stop()
    assert "the earlier 12:30 (12:30 PM) one is cancelled" in out, out
