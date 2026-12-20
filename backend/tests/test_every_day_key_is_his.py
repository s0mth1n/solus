"""Every day key and hour the product builds is his, not the box's (main 12-16).

Six more sites built a calendar reading with time.localtime after the fire cap
was fixed: vault's page month and day, the dream's note window and its once-a-
day guard, the timeline's day, the WhatsApp import's day, the provider-retry
sentence's "tomorrow", the daily notes' "today and yesterday", and the schedule
match's hour. Each is one line, and each was the box's clock.

dates.set_zone(tz) is set once at boot from cfg.timezone, so a module with no
cfg of its own still builds his day. Every test here pins the box to UTC and
sets his zone explicitly, because the sandbox runs Asia/Calcutta and would
otherwise agree with him and prove nothing.
"""
import time

import pytest

from solus import dates, dream, llm, timeline, vault
from solus.store import Store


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


def test_an_unparseable_zone_refuses_rather_than_guessing():
    with pytest.raises(Exception):
        dates.day_in("Not/AZone", time.time())
    assert dates.day_in("", time.time())        # an empty zone is the box


def test_the_vault_page_is_his_month(tmp_path):
    """01 Apr 00:30 for him is 31 Mar in UTC: the page is his month."""
    st = Store(str(tmp_path))
    ts = _ist(2026, 4, 1, 0, 30)
    assert dates.owner_day(ts) == "2026-04-01"
    slug = vault.route(st, "note", "a fact", ts)[1]
    assert slug == "2026-04", f"the page keyed the box's month: {slug}"


def test_the_dreams_window_is_his_days(tmp_path):
    st = Store(str(tmp_path))
    now = time.time()
    st.db.execute(
        "INSERT INTO daily_notes(day, text, ts) VALUES (?,?,?)",
        (dates.owner_day(now), "a note", now))
    st.db.commit()
    got = dream._recent_notes(st, days=2)
    assert got, "the dream read the box's days and found nothing"


def test_the_timeline_day_is_his():
    assert timeline._day(_ist(2026, 3, 3, 0, 30)) == "2026-03-03"


def test_the_retry_sentence_names_his_tomorrow():
    """00:30 his time on the 3rd is still the 2nd in UTC: "tomorrow" has to
    mean the 4th for him, and the clock has to be his."""
    line = llm.LLM._when(_ist(2026, 3, 4, 9, 0))
    assert "09:00" in line, line
    assert "tomorrow" in line or "04 Mar" in line or "4 Mar" in line, line


def test_the_daily_notes_window_is_his_days(tmp_path):
    st = Store(str(tmp_path))
    st.db.execute(
        "INSERT INTO daily_notes(day, text, ts) VALUES (?,?,?)",
        (dates.owner_day(), "today's note", time.time()))
    st.db.commit()
    assert any("today's note" in r for r in st.daily_notes_recent())


def test_a_stored_fact_keeps_his_yesterday_not_the_boxes(tmp_path, monkeypatch):
    """"yesterday" in a fact said at 01:00 his time is HIS yesterday.

    Measured on main 12-20: the store pinned the relative phrase with
    `datetime.now(usage.TZ).date()`, and usage.configure() runs inside the
    app's boot - so a writer that never booted the app (an import, a script,
    a tool that builds its own Store) had usage.TZ as None and got the box's
    day. At 01:00 his time the box is still on the day before his, so
    "yesterday" was stored as TWO days back, which is the one thing a stored
    date must not do.
    """
    from solus import usage
    usage.configure(None)            # a writer that never booted the app
    ts = _ist(2026, 12, 21, 1, 0)    # 19:30 UTC on the 20th
    monkeypatch.setattr(time, "time", lambda: ts)
    st = Store(str(tmp_path))
    rid = st._remember("fact", "the deposit was paid yesterday", ts=ts)
    row = st.db.execute("SELECT text FROM memory WHERE id=?",
                        (rid,)).fetchone()
    assert row["text"].endswith(
        "(resolved: yesterday = Sunday 2026-12-20)"), row["text"]
