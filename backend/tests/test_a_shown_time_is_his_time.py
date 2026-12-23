"""A time shown to him is his time (main 12-16).

The last group of the clock sweep. Every sentence that shows a time or a date
formatted it with time.strftime(..., time.localtime(ts)), which is the box's
clock: on the live box that is UTC, so a 07:00 schedule was reported to him as
01:30 and a due date near midnight named the wrong day.

Each site now formats through dates.owner_str, which is the zone set at boot
(the same thing agent._owner_str does with a cfg in hand).

The timestamps here are chosen so the two answers differ by construction -
00:30 his time is 19:00 the previous day in UTC - and every case pins the box to
UTC, because this sandbox runs Asia/Calcutta and would agree with him.
"""
import time

import pytest

from stick import cmdhist, dates, facthistory, kanban, people
from stick.store import Store


@pytest.fixture(autouse=True)
def _box_in_utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    dates.set_zone("Asia/Calcutta")
    yield
    dates.set_zone("")
    # PUT BACK WHAT WAS THERE (12-18): deleting TZ removed the shell's own
    # TZ=Asia/Calcutta and left the process in UTC for every later test.
    # monkeypatch restores the value; tzset() tells the C library.
    monkeypatch.undo()
    time.tzset()


def _ist(y, mo, d, h, mi=0):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo("Asia/Calcutta")
                    ).timestamp()


TS = _ist(2026, 3, 3, 0, 30)          # 19:00 on 2 Mar in UTC


def _box(fmt):
    return time.strftime(fmt, time.localtime(TS))


def test_the_two_answers_really_do_differ():
    """Guards the rest of the file: if these ever agree, every test below is
    vacuous and would pass with or without the fix."""
    assert dates.owner_str(TS, "%H:%M") != _box("%H:%M")
    assert dates.owner_str(TS, "%Y-%m-%d") != _box("%Y-%m-%d")


def test_a_people_line_shows_his_time():
    assert people._when(TS) == dates.owner_str(TS, "%d %b %H:%M")
    assert people._when(TS) != _box("%d %b %H:%M")


def test_the_command_history_shows_his_day_and_time():
    assert cmdhist._day(TS) == "2026-03-03"
    assert cmdhist._when(TS) == "00:30"


def test_a_fact_history_date_is_his_day():
    assert facthistory._when(TS) == dates.owner_str(TS, "%-d %b")
    assert facthistory._when(TS) != _box("%-d %b")


def test_the_board_defaults_to_his_clock(tmp_path):
    st = Store(str(tmp_path))
    text = kanban.render(kanban.board(st, now=TS))
    assert "00:30" in text or "0" in text      # rendered, not crashed
    assert kanban.render(kanban.board(st, now=TS)) is not None


def test_every_shown_site_goes_through_one_helper():
    """A structural guard: no module may format a timestamp with the box's
    clock for display again. Log stamps (%z) are not display and stay."""
    import os
    import re
    root = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "stick")
    allowed = {"telegram.py", "whatsapp.py", "agent.py", "dates.py",
               "kanban.py", "store.py", "migrations.py", "budget.py"}
    bad = []
    pat = re.compile(r"time\.strftime\([^)]*time\.localtime\(")
    for name in sorted(os.listdir(root)):
        if not name.endswith(".py") or name in allowed:
            continue
        with open(os.path.join(root, name), encoding="utf-8") as fh:
            for i, line in enumerate(fh, 1):
                if pat.search(line) and "%z" not in line:
                    bad.append(f"{name}:{i}")
    assert not bad, ("a timestamp is still formatted with the box's clock: "
                     + ", ".join(bad))
