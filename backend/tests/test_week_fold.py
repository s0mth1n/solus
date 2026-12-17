"""The week fold (row 111): the layer above the day, built from the days.

The row's gap column: "Optional: weekly digest layer for very long
histories". Without it, every question about last month re-reads thirty
transcripts. The week is folded FROM THE DAY FOLDS, not from raw messages, so
it inherits their citations and cannot disagree with them, and it keeps the
day fold's three rules: hashed before and after (a week that changed while it
was being folded is refused), derived and never destructive, and the ceiling
checked before the spend.
"""
import asyncio

from solus import periods
from test_core import make_app


def _app(tmp_path, reply="A week of small things: the boiler, the train.", calls=2):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.model = "test-model"
    app.calls = []

    async def chat(msgs, **kw):
        app.calls.append(msgs)
        if len(app.calls) > calls:
            raise AssertionError("the fold called past its ceiling")
        return {"content": reply, "usage": {"input_tokens": 900}}
    app.llm.chat = chat
    return app, srv


def _fold_day(app, day, body):
    app.store.memory_period_put("day", day, body, [1], "h" * 8)


def test_a_week_is_folded_from_its_days(tmp_path):
    app, srv = _app(tmp_path)
    _fold_day(app, "2026-12-14", "monday: boiler pressure checked")
    _fold_day(app, "2026-12-16", "wednesday: train booked for friday")
    status, note = asyncio.run(periods.fold_week(app, "2026-12-17"))
    srv.stop()
    assert status == "folded", note
    row = app.store.memory_period_get("week", "2026-12-14")
    assert row is not None and "week" in (row["kind"] or "week")
    assert "boiler" in row["body"] or "train" in row["body"], row["body"]


def test_an_unchanged_week_is_not_folded_twice(tmp_path):
    app, srv = _app(tmp_path, calls=1)
    _fold_day(app, "2026-12-15", "tuesday: the plumber came")
    first, _ = asyncio.run(periods.fold_week(app, "2026-12-17"))
    second, note = asyncio.run(periods.fold_week(app, "2026-12-17"))
    srv.stop()
    assert first == "folded" and second == "skipped", (first, second, note)
    assert len(app.calls) == 1, len(app.calls)


def test_a_week_with_no_folded_day_is_skipped_not_invented(tmp_path):
    app, srv = _app(tmp_path)
    status, note = asyncio.run(periods.fold_week(app, "2026-12-17"))
    srv.stop()
    assert status == "skipped", note
    assert app.calls == []


def test_the_night_folds_the_week_after_the_day(tmp_path):
    """The wiring: night_fold has to call the week fold, or the layer exists
    and nothing ever builds it."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    app, srv = _app(tmp_path, calls=2)
    app.cfg.timezone = "Asia/Kolkata"
    app._local_now = lambda ts=None: datetime(2026, 12, 17, 4, 0,
                                              tzinfo=ZoneInfo("Asia/Kolkata"))
    traced = []
    real = app.trace
    app.trace = lambda ev, **kw: (traced.append(ev), real(ev, **kw))[1]

    async def fake_fold_day(_app, day=None):
        _app.store.memory_period_put("day", "2026-12-16", "wednesday: train",
                                     [1], "x" * 8)
        return "folded", "2026-12-16 folded"
    import solus.periods as P
    real_fold = P.fold_day
    P.fold_day = fake_fold_day
    try:
        asyncio.run(P.night_fold(app))
    finally:
        P.fold_day = real_fold
    srv.stop()
    assert "week_fold" in traced, traced
    assert app.store.memory_period_get("week", "2026-12-14") is not None
