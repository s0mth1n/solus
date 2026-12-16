"""A store that cannot be written is a state, not a pass (main 12-17).

Live: the store stopped accepting writes at 21:23:46 and the bot was deaf for
34 minutes. systemctl said active, 0 restarts, the journal kept being written by
another loop, and a grep for locked, OperationalError, database, sqlite or
readonly over the whole window returned nothing - because every writer swallowed
the failure with `except Exception: pass`, and the thing that reports health was
the thing that could not report its own failure.

What this pins: a failed write is traced with the exception it raised, a run of
failures becomes one line he can read, a success after them says so, the store
answers whether it can be WRITTEN, and health says so instead of reporting only
the numbers it last managed to read.
"""
import asyncio
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

from solus import health as healthmod  # noqa: E402
from solus.store import Store  # noqa: E402
from test_core import make_app, run  # noqa: E402


class _Refusing:
    """A db handle that will not take a write, the way a wedged sqlite did."""

    def __init__(self):
        self.fail = True

    def execute(self, *a, **k):
        if self.fail:
            raise sqlite3.OperationalError("database is locked")
        return self._real.execute(*a, **k)

    def commit(self):
        if self.fail:
            raise sqlite3.OperationalError("database is locked")
        return self._real.commit()

    def close(self):
        return self._real.close()


def test_a_failed_write_is_traced_not_swallowed(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        seen = []
        real = app.trace

        def spy(ev, *a, **k):
            seen.append(ev)
            return real(ev, *a, **k)
        app.trace = spy
        app.store.write_fail_hook = app._store_write_failed
        boom = _Refusing()
        boom._real = app.store.db._raw
        app.store.db._raw = boom       # the connection, where every write lands
        try:
            app.store.kv_set("alive_ts", str(time.time()))
            raise AssertionError("the write should have raised")
        except sqlite3.OperationalError:
            pass
        assert "store_write_failed" in seen, seen[-8:]
    finally:
        srv.stop()


def test_three_failures_say_one_line_and_the_line_is_not_repeated(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        said = []

        async def say(text, **kw):
            said.append(text)
            return 1
        app._say = say

        async def go():
            for n in (1, 2, 3, 4, 5):
                app._store_write_failed(
                    sqlite3.OperationalError("database is locked"), n)
            await asyncio.sleep(0)
        run(go())
        assert len(said) == 1, said
        assert "cannot save anything" in said[0], said
    finally:
        srv.stop()


def test_a_write_that_works_again_says_so(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        said = []

        async def say(text, **kw):
            said.append(text)
            return 1
        app._say = say
        app.store.write_ok_hook = app._store_write_recovered
        app.store._write_fails = 2
        app._store_said_failed = True      # he was told it stopped

        async def go():
            app.store.kv_set("probe_ok", "1")
            await asyncio.sleep(0)
        run(go())
        assert said == ["Saving works again."], said
    finally:
        srv.stop()


def test_the_store_answers_whether_it_can_be_written(tmp_path):
    st = Store(str(tmp_path))
    try:
        assert st.writable() is True
        boom = _Refusing()
        boom._real = st.db
        st.db = boom
        assert st.writable() is False, (
            "a store that cannot take a write must not claim it can")
    finally:
        st.close()


def test_health_reports_a_store_that_cannot_be_written(tmp_path):
    """The failure that hides every other failure: the box looks fine and is
    not writing anything."""
    data = tmp_path / "data"
    data.mkdir()
    st = Store(str(data))
    st.close()
    db = data / "solus.db"
    try:
        os.chmod(db, 0o444)             # readable, not writable
        got = healthmod._store(str(data))
        assert got["ok"] is True, got
        assert got["writable"] is False, got
        assert "write" in got["error"], got
        import json as _json
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(_json.dumps({
            "data_dir": str(data),
            "providers": [{"name": "p1", "base_url": "http://127.0.0.1:9",
                           "api_key_env": "K1", "model": "m1"}],
            "telegram": {"token": "t", "allowed_users": [1]},
        }))
        os.environ["K1"] = "test"
        # the line health builds from that answer, driven on the store result
        # the probe really returned above
        real = healthmod._store
        healthmod._store = lambda _d: got
        try:
            h = healthmod.health(str(cfg_path), probe_telegram=False)
        finally:
            healthmod._store = real
        assert h["store"]["writable"] is False, h["store"]
        assert not h["ok"], h["problems"]
        assert any("write" in p for p in h["problems"]), h["problems"]
    finally:
        os.chmod(db, 0o644)


def test_a_write_outside_kv_is_counted_too(tmp_path):
    """THE POINT OF THE WRAPPER (main 12-17): the store has writers all over the
    tree, and a rule that lives in one of them is a rule the next writer does
    not have. Every write goes through the guarded connection, so a failing
    add_message is counted exactly like a failing kv_set."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        seen = []
        real = app.trace

        def spy(ev, *a, **k):
            seen.append(ev)
            return real(ev, *a, **k)
        app.trace = spy
        app.store.write_fail_hook = app._store_write_failed
        boom = _Refusing()
        boom._real = app.store.db._raw
        app.store.db._raw = boom
        try:
            app.store.add_message("chat", "assistant", "hello")
            raise AssertionError("the write should have raised")
        except sqlite3.OperationalError:
            pass
        assert "store_write_failed" in seen, seen[-8:]
    finally:
        srv.stop()


def test_a_commit_that_fails_is_counted_too(tmp_path):
    """A wedged sqlite can take the statement and refuse the commit: the row is
    not there and nothing was saved."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        seen = []
        real = app.trace

        def spy(ev, *a, **k):
            seen.append(ev)
            return real(ev, *a, **k)
        app.trace = spy
        app.store.write_fail_hook = app._store_write_failed

        class _CommitRefuses:
            def __init__(self, real_db):
                self._real = real_db

            def execute(self, *a, **k):
                return self._real.execute(*a, **k)

            def commit(self):
                raise sqlite3.OperationalError("disk I/O error")

            def __getattr__(self, name):
                return getattr(self._real, name)

        app.store.db._raw = _CommitRefuses(app.store.db._raw)
        try:
            app.store.kv_set("alive_ts", str(time.time()))
            raise AssertionError("the commit should have raised")
        except sqlite3.OperationalError:
            pass
        assert "store_write_failed" in seen, seen[-8:]
    finally:
        srv.stop()


def test_a_single_failure_that_recovers_says_nothing_at_all(tmp_path):
    """THE FLAP (gate 12-17): one failure, one success, repeated, told him
    "Saving works again." three times and never told him anything stopped."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        said = []

        async def say(text, **kw):
            said.append(text)
            return 1
        app._say = say
        app.store.write_fail_hook = app._store_write_failed
        app.store.write_ok_hook = app._store_write_recovered
        boom = _Refusing()
        boom._real = app.store.db._raw
        app.store.db._raw = boom

        async def go():
            for _ in range(3):
                try:
                    app.store.kv_set("probe", "1")
                except sqlite3.OperationalError:
                    pass
                boom.fail = False           # it works again
                app.store.kv_set("probe", "1")
                boom.fail = True
                await asyncio.sleep(0)
        run(go())
        assert said == [], said
    finally:
        srv.stop()


def test_three_in_a_row_then_a_success_gives_the_pair(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        said = []

        async def say(text, **kw):
            said.append(text)
            return 1
        app._say = say
        app.store.write_fail_hook = app._store_write_failed
        app.store.write_ok_hook = app._store_write_recovered
        boom = _Refusing()
        boom._real = app.store.db._raw
        app.store.db._raw = boom

        async def go():
            for _ in range(3):
                try:
                    app.store.kv_set("probe", "1")
                except sqlite3.OperationalError:
                    pass
            boom.fail = False
            app.store.kv_set("probe", "1")
            await asyncio.sleep(0)
        run(go())
        assert len(said) == 2, said
        assert "cannot save anything" in said[0]
        assert said[1] == "Saving works again."
    finally:
        srv.stop()


def test_the_trace_is_written_at_the_edges_not_on_every_failure(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    try:
        seen = []
        real = app.trace
        app.trace = lambda ev, *a, **k: (seen.append(ev), real(ev, *a, **k))[1]
        for n in range(1, 51):
            app._store_write_failed(
                sqlite3.OperationalError("database is locked"), n)
        assert seen.count("store_write_failed") == 2, seen
    finally:
        srv.stop()
