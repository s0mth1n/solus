"""A hand-back left waiting when the process stopped says so at boot (12-17).

A piece that runs past the delivery boundary says "waiting on your tap" and
then lives only in memory. A restart drops it and the card dies with the
process, so nothing ever says the tap never landed: he is left with a
sentence that reads like something still in flight. The trace is the only
record, so it is read once at boot: a handback_waiting with no matching
done, failed or cancelled is a piece that did not finish, and it gets one
line - once, not on every restart.
"""
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 23, 50, tzinfo=IST)


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    said = []

    async def say(t, reply_to=None, **kw):
        said.append(str(t))
        return True
    app._say = say
    return app, srv, said


def _write(app, *events):
    with open(app._log_path, "a", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")


def test_a_waiting_piece_with_no_end_is_said_once(tmp_path):
    app, srv, said = _app(tmp_path)
    _write(app, {"ts": 10.0, "event": "handback_waiting", "id": 4,
                 "tool": "send_person", "card": True})
    try:
        asyncio.run(app._say_handback_orphans())
        asyncio.run(app._say_handback_orphans())    # the next boot
    finally:
        srv.stop()
    assert len(said) == 1, said
    assert "no ending recorded" in said[0], said
    # THE OUTCOME IS NOT OBSERVED (main 12-17): a completion whose line was
    # lost in the crash reads exactly like a tap that never landed, so the
    # line may not say which it was. This assertion used to pin "never went
    # through", a claim the scan cannot back.
    assert "never went through" not in said[0], said
    assert "can't tell whether it went through" in said[0], said


def test_a_piece_that_finished_is_not_an_orphan(tmp_path):
    app, srv, said = _app(tmp_path)
    _write(app,
           {"ts": 10.0, "event": "handback_waiting", "id": 4,
            "tool": "send_person"},
           {"ts": 12.0, "event": "handback_done", "id": 4,
            "tool": "send_person", "late": True})
    try:
        asyncio.run(app._say_handback_orphans())
    finally:
        srv.stop()
    assert said == [], said


def test_a_cancelled_piece_is_not_an_orphan(tmp_path):
    app, srv, said = _app(tmp_path)
    _write(app,
           {"ts": 10.0, "event": "handback_waiting", "id": 4,
            "tool": "send_person"},
           {"ts": 11.0, "event": "handback_cancelled", "id": 4,
            "tool": "send_person"})
    try:
        asyncio.run(app._say_handback_orphans())
    finally:
        srv.stop()
    assert said == [], said


def test_two_orphans_are_one_line(tmp_path):
    app, srv, said = _app(tmp_path)
    _write(app,
           {"ts": 10.0, "event": "handback_waiting", "id": 4,
            "tool": "send_person"},
           {"ts": 11.0, "event": "handback_waiting", "id": 5,
            "tool": "history_search"})
    try:
        asyncio.run(app._say_handback_orphans())
    finally:
        srv.stop()
    assert len(said) == 1, said
    assert "2 things have no ending recorded" in said[0], said


def test_a_torn_line_in_the_trace_is_not_a_crash(tmp_path):
    """A process killed mid-write leaves a half line: the scan reads past it
    rather than failing the boot."""
    app, srv, said = _app(tmp_path)
    with open(app._log_path, "a", encoding="utf-8") as f:
        f.write('{"ts": 9.0, "event": "handback_wait\n')
    _write(app, {"ts": 10.0, "event": "handback_waiting", "id": 4,
                 "tool": "send_person"})
    try:
        asyncio.run(app._say_handback_orphans())
    finally:
        srv.stop()
    assert len(said) == 1, said


def test_a_say_that_fails_does_not_mark_the_orphan(tmp_path):
    """Say first, then mark. Marking before the line meant a death in between
    left the next boot silent about an orphan it had recorded as said - the
    silent loss this scan exists to end."""
    app, srv, said = _app(tmp_path)
    _write(app, {"ts": 10.0, "event": "handback_waiting", "id": 4,
                 "tool": "send_person"})
    boom = {"on": True}

    async def say(t, reply_to=None, **kw):
        if boom["on"]:
            raise RuntimeError("transport down")
        said.append(str(t))
        return True
    app._say = say
    try:
        asyncio.run(app._say_handback_orphans())    # the line never went
        boom["on"] = False
        asyncio.run(app._say_handback_orphans())    # the next boot says it
    finally:
        srv.stop()
    assert len(said) == 1, said
    assert "no ending recorded" in said[0], said


def test_a_line_with_a_bad_ts_does_not_crash_the_boot(tmp_path):
    """A valid JSON line with a non-numeric ts raised ValueError outside any
    try and took the boot down. A health scan that can kill the app is worse
    than the thing it reports."""
    app, srv, said = _app(tmp_path)
    _write(app, {"ts": "not-a-time", "event": "handback_waiting", "id": 4,
                 "tool": "send_person"})
    try:
        asyncio.run(app._say_handback_orphans())
    finally:
        srv.stop()
    assert len(said) == 1, said


def test_a_slow_piece_at_boot_is_not_called_a_tap(tmp_path):
    """The record says the piece had no card (12-19): a slow search announced
    at boot as "waiting for your tap" named a cause nothing measured."""
    app, srv, said = _app(tmp_path)
    _write(app, {"ts": 10.0, "event": "handback_waiting", "id": 4,
                 "tool": "history_search", "card": False})
    try:
        asyncio.run(app._say_handback_orphans())
    finally:
        srv.stop()
    assert len(said) == 1, said
    assert "no ending recorded" in said[0], said
    assert "your tap" not in said[0], said
    assert "no result from it" in said[0], said
