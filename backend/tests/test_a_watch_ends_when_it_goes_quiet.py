"""A watch ends on its own when it has nothing to say (12-19).

Backlog block 3, "Watches look everywhere and always end": every watch ends on
its condition, 14 quiet days, or the work it belongs to closing. Only the first
and an explicit stop existed. A page that never changed and a topic nobody
mentioned left an active row checking for ever - a promise ("I'll keep an eye
on it") that quietly stopped being true while the sweep kept paying for it.

THE CLOCK IS THE WATCH'S OWN: the last time it fired, or when it was armed if
it never has. A watch armed before this column existed carries 0, and an
unknown age is not evidence of staleness, so those are left alone.
"""
import asyncio
import time
from datetime import datetime

from solus.store import Store


def _store(tmp_path):
    return Store(str(tmp_path))


def _watch(store, age_days, fired_days=None, url="https://s.dev/a"):
    now = time.time()
    wid = store.watch_add(url, "changed", None, 3600,
                          now + 3600, created=now - age_days * 86400)
    if fired_days is not None:
        store.watch_fired(wid, now - fired_days * 86400)
    return wid


def test_a_watch_quiet_for_fourteen_days_ends(tmp_path):
    store = _store(tmp_path)
    wid = _watch(store, age_days=15)
    ended = store.watch_expire_quiet(time.time())
    assert [w["id"] for w in ended] == [wid], ended
    assert store.watch_list() == [], "the ended watch is still active"


def test_a_young_watch_is_left_alone(tmp_path):
    store = _store(tmp_path)
    _watch(store, age_days=2)
    assert store.watch_expire_quiet(time.time()) == []
    assert len(store.watch_list()) == 1


def test_a_watch_that_fired_yesterday_is_not_quiet(tmp_path):
    """The age is not the arming date: a watch that fired yesterday has
    something to say and keeps going."""
    store = _store(tmp_path)
    _watch(store, age_days=40, fired_days=1)
    assert store.watch_expire_quiet(time.time()) == []
    assert len(store.watch_list()) == 1


def test_a_watch_of_unknown_age_is_not_expired_on_sight(tmp_path):
    """Rows written before the column existed carry 0. Expiring them would
    end every watch on the box the first time this build boots."""
    store = _store(tmp_path)
    wid = store.watch_add("https://s.dev/b", "changed", None, 3600,
                          time.time() + 3600, created=0)
    assert store.watch_expire_quiet(time.time()) == []
    assert [w["id"] for w in store.watch_list()] == [wid]


def test_an_old_watch_is_dated_from_its_last_fire(tmp_path):
    """THE BOX THAT MATTERS (12-19): every watch armed before the column
    existed carries 0, so a guard that skipped 0 would skip exactly the stale
    watches this change is about. Migration 7 dates them."""
    from solus import migrations

    store = _store(tmp_path)
    now = time.time()
    wid = store.watch_add("https://s.dev/old", "changed", None, 3600,
                          now + 3600, created=0)
    store.watch_fired(wid, now - 40 * 86400)
    migrations._watches_created(store.db)
    row = [w for w in store.watch_list() if w["id"] == wid][0]
    assert row["created"] == now - 40 * 86400
    # and it is quiet by its own record, so it ends
    assert [w["id"] for w in store.watch_expire_quiet(now)] == [wid]


def test_an_old_watch_that_never_fired_is_dated_from_the_upgrade(tmp_path):
    """The other half: no fire to date it from, so the upgrade is the only
    evidence there is. It is not ended on sight - it ends 14 days later."""
    from solus import migrations

    store = _store(tmp_path)
    now = time.time()
    wid = store.watch_add("https://s.dev/old2", "changed", None, 3600,
                          now + 3600, created=0)
    migrations._watches_created(store.db)
    row = [w for w in store.watch_list() if w["id"] == wid][0]
    assert abs(row["created"] - now) < 5, row["created"]
    assert store.watch_expire_quiet(now) == []
    assert [w["id"] for w in store.watch_expire_quiet(now + 15 * 86400)] == [wid]


def test_he_hears_one_line_for_each_watch_that_ends(tmp_path):
    """The ending is said, not silent: a watch that stops watching without a
    word is the same defect as one that never started."""
    from test_core import make_app, run

    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app._local_now = lambda ts=None: datetime(2026, 12, 20, 12, 0)
        _watch(app.store, age_days=20, url="https://s.dev/price")
        run(app._expire_quiet_watches())
        said = [b for k, b in app.tg.sent if k == "text"]
        assert len(said) == 1, said
        assert "https://s.dev/price" in said[0]
        assert "14 days" in said[0], said[0]
        assert app.store.watch_list() == []
    finally:
        srv.stop()


def test_a_watch_that_ends_at_night_is_held_not_said(tmp_path):
    """Quiet hours are the whole point of the shape (#267): a watch that goes
    quiet at 03:00 must not tell him at 03:00. It is held and flushed with
    the morning's lines, like every other autonomous message."""
    from test_core import make_app, run

    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        app._local_now = lambda ts=None: datetime(2026, 12, 20, 3, 0)
        _watch(app.store, age_days=20, url="https://s.dev/night")
        run(app._expire_quiet_watches())
        said = [b for k, b in app.tg.sent if k == "text"]
        assert said == [], f"he was woken at 03:00: {said}"
        held = app.store.held_all()
        assert len(held) == 1, held
        assert "https://s.dev/night" in held[0]["text"]
        assert app.store.watch_list() == []
    finally:
        srv.stop()


def test_one_beat_ends_a_quiet_watch_and_says_so(tmp_path, monkeypatch):
    """The beat, not only the pieces: this is the test that reds if the call
    is taken out of `_watch_loop` (#96 review).

    The rest of this file drives `watch_expire_quiet` and `_expire_quiet_watches`
    directly, so removing the line that calls them in the loop left every test
    green - a check that could not fail because it never touched the path it
    stood for. One pass of the real loop is what closes that.
    """
    import contextlib

    from test_core import FakeTG, make_app, run

    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        # noon, so the line is sent rather than held: quiet hours have their
        # own test below, and a test that passes or fails by the hour it runs
        # at is the defect quiet.local_hour's docstring already names
        app._local_now = lambda ts=None: datetime(2026, 12, 20, 12, 0)
        now = time.time()
        wid = app.store.watch_add("https://s.dev/quiet", "changed", None, 3600,
                                  now + 3600, created=now - 15 * 86400)
        app._stopping = False

        async def one_beat():
            task = asyncio.create_task(app._watch_loop())
            await asyncio.sleep(0.05)     # the body runs before the 20s wait
            app._stopping = True
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        run(one_beat())
        assert [w["id"] for w in app.store.watch_list()] == [], \
            "the quiet watch survived a beat"
        said = [b for k, b in app.tg.sent if k == "text"]
        assert any("nothing changed in" in s for s in said), said
        assert wid not in [w["id"] for w in app.store.watch_list()]
    finally:
        srv.stop()
