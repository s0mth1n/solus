"""The day fold (row 111): derived, cited, and refused rather than wrong.

The rule: a rollup that loses the original day is worse than no rollup. So
every test here is about what the fold cannot do - lose the day, write over a
day that changed, or spend past its limit - rather than about the words it
produces.
"""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from solus import periods
from test_core import make_app

IST = ZoneInfo("Asia/Kolkata")
DAY = "2026-12-16"


def _app(tmp_path, reply="A quiet day: he asked about the boiler.",
         usage=True, calls=1):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.timezone = "Asia/Kolkata"
    app.cfg.model = "test-model"
    app._local_now = lambda ts=None: datetime(2026, 12, 17, 4, 0, tzinfo=IST)
    app.said = []

    async def say(text, **kw):
        app.said.append(text)
        return True
    app._say = say
    app.calls = []

    async def chat(msgs, **kw):
        app.calls.append(msgs)
        if calls and len(app.calls) > calls:
            raise AssertionError("the fold called past its ceiling")
        out = {"content": reply}
        if usage:
            out["usage"] = {"input_tokens": 1200}
        return out
    app.llm.chat = chat
    # a day of talk, in his zone
    start, _end = periods.day_bounds(DAY, "Asia/Kolkata")
    for i, (role, text) in enumerate((
            ("user", "check the boiler pressure tomorrow"),
            ("assistant", "noted, 8am"),
            ("user", "i think the plumber might come friday, not sure"))):
        app.store.db.execute(
            "INSERT INTO messages(session, role, content, ts)"
            " VALUES ('chat', ?, ?, ?)", (role, text, start + 3600 + i * 60))
    app.store.db.commit()
    return app, srv


def _fold(app):
    return asyncio.run(periods.fold_day(app, DAY))


def test_a_fold_names_its_sources_and_leaves_the_day_alone(tmp_path):
    app, srv = _app(tmp_path)
    try:
        status, note = _fold(app)
        assert status == "folded", note
        row = app.store.memory_period_get("day", DAY)
        assert row is not None
        ids = [r["id"] for r in app.store.memory_day_rows(
            *periods.day_bounds(DAY, "Asia/Kolkata"), "chat")]
        assert sorted(__import__("json").loads(row["source_ids"])) == \
            sorted(ids)
        # the day itself is untouched, row for row
        after = app.store.memory_day_rows(
            *periods.day_bounds(DAY, "Asia/Kolkata"), "chat")
        assert len(after) == 3 and after[0]["content"].startswith(
            "check the boiler")
        # and it is not a fact: recall's table never sees it
        assert app.store.db.execute(
            "SELECT COUNT(*) AS n FROM memory WHERE text LIKE '%quiet day%'"
        ).fetchone()["n"] == 0
    finally:
        srv.stop()


def test_the_same_day_twice_costs_nothing_the_second_time(tmp_path):
    app, srv = _app(tmp_path)
    try:
        assert _fold(app)[0] == "folded"
        assert len(app.calls) == 1
        status, note = _fold(app)
        assert status == "skipped" and "already folded" in note
        assert len(app.calls) == 1, "a fold re-asked for a day that had not changed"
    finally:
        srv.stop()


def test_a_day_that_changes_mid_fold_is_refused_not_summarised(tmp_path):
    """The concurrent-edit rule, from Iva's night-periods.ts (input_hash and
    body_hash in the period's frontmatter): a summary of a day that has
    already changed is a false record, so nothing is written."""
    app, srv = _app(tmp_path)
    try:
        original = app.llm.chat

        async def chat_then_he_speaks(msgs, **kw):
            out = await original(msgs, **kw)
            start, _ = periods.day_bounds(DAY, "Asia/Kolkata")
            app.store.db.execute(
                "INSERT INTO messages(session, role, content, ts)"
                " VALUES ('chat', 'user', 'and book the plumber', ?)",
                (start + 7200,))
            app.store.db.commit()
            return out
        app.llm.chat = chat_then_he_speaks
        status, note = _fold(app)
        assert status == "refused", note
        assert "changed" in note and "nothing was written" in note
        assert app.store.memory_period_get("day", DAY) is None
        # the message he sent is in the record, not lost with the fold
        assert any("book the plumber" in r["content"] for r in
                   app.store.memory_day_rows(
                       *periods.day_bounds(DAY, "Asia/Kolkata"), "chat"))
    finally:
        srv.stop()


def test_unknown_usage_closes_the_gate(tmp_path):
    """Fail closed: no usage reported means we cannot say what it cost, and
    the account that cannot afford a blind spend is his free one."""
    app, srv = _app(tmp_path, usage=False)
    try:
        with pytest.raises(periods.UnknownUsage):
            _fold(app)
        assert app._night_gate["unknown"] is True
        # and the NEXT call does not go out at all
        with pytest.raises(periods.UnknownUsage):
            _fold(app)
        assert len(app.calls) == 1
    finally:
        srv.stop()


def test_the_ceiling_is_checked_before_the_call(tmp_path):
    app, srv = _app(tmp_path)
    try:
        # the raise allowance already spent, so the limit is a limit
        app._night_gate = {"calls": periods.CALLS, "tokens": 0,
                           "raises": periods.RAISES, "unknown": False}
        with pytest.raises(periods.NightCeiling):
            _fold(app)
        assert app.calls == [], "the fold spent a call past its ceiling"
    finally:
        srv.stop()


def test_a_night_with_no_day_says_nothing_and_writes_nothing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        status, note = asyncio.run(periods.fold_day(app, "2026-12-01"))
        assert status == "skipped" and "nothing was said" in note
        assert app.calls == []
    finally:
        srv.stop()


def test_a_raise_lifts_the_limit_to_the_ceiling(tmp_path):
    """A raise has to lift the limit to something, and that something is the
    ceiling: MAX_CALLS and MAX_INPUT_TOKENS are what a raised night may spend
    and were named in the module without ever being read."""
    app, srv = _app(tmp_path)
    try:
        app._night_gate = {"calls": periods.CALLS, "tokens": 0,
                           "raises": 0, "unknown": False}
        asyncio.run(periods._ask(app, "p", "a short day", "the day"))
        assert len(app.calls) == 1, "the raise did not let the call through"
        gate = app._night_gate
        assert gate["raises"] == 1
        assert gate["limits"] == {"calls": periods.MAX_CALLS,
                                  "tokens": periods.MAX_INPUT_TOKENS}
    finally:
        srv.stop()


def test_a_call_past_the_ceiling_is_refused_even_with_a_raise_left(tmp_path):
    app, srv = _app(tmp_path)
    try:
        # past the soft input limit, both raises unspent, and the next call
        # on its own is bigger than the ceiling allows
        app._night_gate = {"calls": 1, "tokens": periods.INPUT_TOKENS,
                           "raises": 0, "unknown": False}
        big = "x" * (3 * periods.MAX_INPUT_TOKENS)
        with pytest.raises(periods.NightCeiling) as caught:
            asyncio.run(periods._ask(app, "p", big, "the day"))
        assert "ceiling" in str(caught.value), str(caught.value)
        assert app.calls == [], "the fold spent a call past its ceiling"
        assert app._night_gate["raises"] == 0, (
            "a raise was spent on a call the ceiling refuses anyway")
    finally:
        srv.stop()
