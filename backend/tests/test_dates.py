import importlib.util
from datetime import date

import pytest

from solus import dates
from tests.test_fixes import make_app

WED = date(2026, 12, 9)

# A MISSING PACKAGE IS NOT A FAILING TEST (12-16). The Hinglish half needs the
# transliterator that solus/translit.py imports lazily, and on a box built
# without requirements.txt it is simply absent - twelve failures that said
# nothing about the code. The Latin half runs either way, which is why this is
# a marker on the Hinglish tests rather than a skip at module scope.
_needs_translit = pytest.mark.skipif(
    importlib.util.find_spec("indic_transliteration") is None,
    reason="needs indic-transliteration (requirements.txt): the Devanagari "
           "half of the Hinglish path cannot run without it")


@pytest.mark.parametrize("text,phrase,want", [
    ("remind me next monday", "next monday", "Monday 2026-12-14"),
    ("friday 8am", "friday", "Friday 2026-12-11"),
    ("this wednesday", "this wednesday", "Wednesday 2026-12-09"),
    ("next wednesday", "next wednesday", "Wednesday 2026-12-16"),
    ("last friday", "last friday", "Friday 2026-12-04"),
    ("in 3 weeks", "in 3 weeks", "Wednesday 2026-12-30"),
    ("2 days ago", "2 days ago", "Monday 2026-12-07"),
    ("due 22 dec", "22 dec", "Tuesday 2026-12-22"),
    ("dec 22nd", "dec 22nd", "Tuesday 2026-12-22"),
    ("day after tomorrow", "day after tomorrow", "Friday 2026-12-11"),
    ("in 2 months", "in 2 months", "Tuesday 2027-02-09"),
])
def test_resolve(text, phrase, want):
    got = {p: dates.fmt(d) for p, d in dates.resolve(text, WED)}
    assert got[phrase] == want


def test_past_day_rolls_to_next_year():
    d = dates.resolve("on 3 jan", WED)[0][1]
    assert d == date(2027, 1, 3)


def test_front_prompt_carries_resolved_date(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    sys_ = app._front_messages("remind me next monday at 9")[0]["content"]
    srv.stop()
    assert "do not recount" in sys_ and '"next monday" = ' in sys_
    # and the date it names really is a Monday
    import re
    m = re.search(r'"next monday" = Monday (\d{4})-(\d\d)-(\d\d)', sys_)
    assert m and date(*map(int, m.groups())).weekday() == 0


def test_a_promised_check_back_is_built_from_the_clock_it_is_given():
    """_check_back_due read the wall clock, so a promise made under any other
    clock - a test's frozen one, or a caller that already holds its own now -
    resolved against the real date instead. Same defect _parse_when had
    (main 12-15). "tomorrow evening" promised at 21:00 on Tue 15 Dec is
    Wed 16 Dec 18:00, whatever the wall clock says when this runs."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus.agent import _check_back_due
    tz = "Asia/Calcutta"
    now = datetime(2026, 12, 15, 21, 0, tzinfo=ZoneInfo(tz)).timestamp()
    due = _check_back_due("tomorrow evening", tz, now=now)
    got = datetime.fromtimestamp(due, ZoneInfo(tz))
    assert (got.year, got.month, got.day, got.hour) == (2026, 12, 16, 18), (
        got, "built from the wall clock, not the one it was given")


# His language, in the script the ASR produces. The sentences are his:
# "Kal shaam ko paanch baje Suresh ko phone karna hai" is what the
# hinglish-call fixture speaks, and the Devanagari ones are what an Indian
# accent comes back as (the same sentence through the live service).
@_needs_translit
@pytest.mark.parametrize("text,phrase,want", [
    ("Kal shaam ko paanch baje Suresh ko phone karna hai",
     "kal", "Thursday 2026-12-10"),
    ("कल शाम पाँच बजे सुरेश को फोन करना है", "kal", "Thursday 2026-12-10"),
    ("कल दोपहर तीन बजे प्रिया को मिलना है", "kal", "Thursday 2026-12-10"),
    ("आज रात दस बजे", "aj", "Wednesday 2026-12-09"),
    ("परसों सुबह नौ बजे", "parason", "Friday 2026-12-11"),
    ("aaj shaam", "aaj", "Wednesday 2026-12-09"),
])
def test_hinglish_day_words_resolve_in_both_scripts(text, phrase, want):
    got = {p: dates.fmt(d) for p, d in dates.resolve(text, WED)}
    assert got[phrase] == want, got


@pytest.mark.parametrize("text,hour", [
    ("कल शाम पाँच बजे", 17),      # the part of day says which half
    ("कल दोपहर तीन बजे", 15),
    ("कल सुबह नौ बजे", 9),
    ("कल रात दो बजे", 2),         # "raat do baje" is 2am, not 14
    ("kal shaam paanch baje", 17),
    ("kal raat das baje", 22),
    ("teen baje", 15),            # no part of day: the afternoon
    ("kal dopahar", 14),          # a part of day with no clock
    ("कल सुबह", 9),
])
@_needs_translit
def test_hinglish_clock(text, hour):
    got = dates.clock(text)
    assert got and got[0] == hour, got


@_needs_translit
def test_a_bare_day_word_has_no_hour():
    """"kal" alone is a day, not a time: the caller asks rather than
    inventing an hour."""
    d, hh, mm = dates.when("kal", WED)
    assert (d, hh, mm) == (date(2026, 12, 10), None, None)


@_needs_translit
def test_a_hinglish_when_schedules_in_his_zone():
    """The scheduling parser, on his sentence: the reminder lands at 5pm
    on the day "kal" means, in his zone, not the process one."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus.agent import _parse_when
    tz = "Asia/Calcutta"
    now = datetime(2026, 12, 9, 10, 0, tzinfo=ZoneInfo(tz)).timestamp()
    for phrase, want in [("कल दोपहर तीन बजे", "2026-12-10 15:00"),
                         ("kal shaam paanch baje", "2026-12-10 17:00"),
                         ("aaj raat das baje", "2026-12-09 22:00")]:
        got = _parse_when(phrase, tz, now=now)
        assert got, phrase
        assert datetime.fromtimestamp(got[1], ZoneInfo(tz)).strftime(
            "%Y-%m-%d %H:%M") == want, (phrase, got)
    # and a bare day word is still a question, never a guessed hour
    assert _parse_when("kal", tz, now=now) is None


@_needs_translit
def test_a_hinglish_promise_check_back_lands_where_he_said():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus.agent import _check_back_due
    tz = "Asia/Calcutta"
    now = datetime(2026, 12, 9, 21, 0, tzinfo=ZoneInfo(tz)).timestamp()
    due = _check_back_due("कल शाम पाँच बजे", tz, now=now)
    got = datetime.fromtimestamp(due, ZoneInfo(tz))
    assert (got.month, got.day, got.hour) == (12, 10, 17), got


@_needs_translit
def test_the_front_prompt_carries_the_hinglish_date_and_clock(tmp_path):
    """Through the prompt builder the front door really uses: the model is
    handed "kal" already worked out, with the hour his sentence gave."""
    from datetime import timedelta
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    sys_ = app._front_messages("कल शाम पाँच बजे सुरेश को फोन करना है")[0]["content"]
    tomorrow = app._local_now().date() + timedelta(days=1)
    srv.stop()
    assert f'"kal" = {dates.fmt(tomorrow)} 17:00' in sys_, sys_[-800:]


def test_a_month_with_no_day_is_resolved():
    """12-19: "we're going to goa in march" stored his words with nothing
    pinned, so a question about March could not find it by date. A month on
    its own names the first of that month, and rolls to next year when it has
    passed."""
    import datetime
    from solus import dates
    today = datetime.date(2026, 12, 19)
    got = dates.resolve("we're going to goa in march", today)
    assert got and got[0][1] == datetime.date(2027, 3, 1), got
    assert "2027-03-01" in dates.annotate("we're going to goa in march",
                                          today)
    got = dates.resolve("the shoot is in february", datetime.date(2027, 1, 5))
    assert got and got[0][1] == datetime.date(2027, 2, 1), got
