"""The write-ahead log is checkpointed on purpose, and the result is written
down whether it worked or not.

On the deployed box the WAL was 4.1 MB - exactly SQLite's autocheckpoint
threshold at 4 KB pages - and had not moved since 22:03, behind a SIGBUS at
22:04:27. Nothing in the tree set wal_autocheckpoint and nothing checkpointed
explicitly, so "the WAL is stuck at the threshold" was a fact found after a
crash instead of one the log already held (main 12-17).

These tests are about the trace, not the pragma alone: a checkpoint that runs
and fails silently would leave the next crash exactly as hard to explain.
"""

import json
import os
import sqlite3
import time

from solus import loops
from solus.store import (WAL_AUTOCHECKPOINT_PAGES, Store, wal_env,
                         wal_problem)
from test_core import make_app, run


def _log(app_or_store, event):
    path = os.path.join(app_or_store.data_dir, "log.jsonl")
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("event") == event:
                    out.append(row)
    except OSError:
        pass
    return out


def _fill(store, n=400):
    for i in range(n):
        store.kv_set(f"wal-test-{i}", "x" * 200)
    return store


def test_the_autocheckpoint_limit_is_set_and_traced(tmp_path):
    # NAMED, NOT INHERITED: the value is SQLite's own default, and the point
    # of setting it is that the log can say what the limit is.
    st = Store(str(tmp_path))
    got = [r for r in _log(st, "wal_config")]
    assert got, "opening the store must record what the connection got"
    row = got[-1]
    assert row["wal_autocheckpoint"] == WAL_AUTOCHECKPOINT_PAGES == 1000, row
    assert str(row["journal_mode"]).lower() == "wal", row
    # the fact that rules out the classic truncated-mapping SIGBUS
    assert row["mmap_size"] == 0, row
    # and the sizes a checkpoint depends on are in the same line
    for key in ("dir_free_mb", "shm_mb", "page_size"):
        assert key in row, (key, row)


def test_a_checkpoint_that_works_is_traced_with_its_numbers(tmp_path):
    st = _fill(Store(str(tmp_path)))
    res = st.wal_checkpoint()
    assert res["ok"] is True, res
    assert res["busy"] == 0, res
    assert res["wal_after"] == 0, res
    row = _log(st, "wal_checkpoint")[-1]
    assert row["ok"] is True, row
    assert row["mode"] == "TRUNCATE", row
    assert row["busy"] == 0, row
    # the numbers, not the attempt: pages in, pages copied, and the size after
    assert "log_pages" in row and "checkpointed" in row, row
    assert row["wal_kb_after"] == 0, row
    assert row["dir_free_mb"] is not None, row
    assert not _log(st, "wal_checkpoint_failed")


def test_a_checkpoint_that_cannot_finish_is_traced_and_explained(tmp_path):
    # A READER THAT WILL NOT LET GO is the ordinary way this fails, and it is
    # the shape of the deployed box: the WAL keeps its pages and does not
    # move. The line has to say so, with the numbers, at the time it happens.
    st = _fill(Store(str(tmp_path)))
    other = sqlite3.connect(os.path.join(str(tmp_path), "solus.db"),
                            timeout=1.0)
    try:
        other.execute("BEGIN")
        other.execute("SELECT count(*) FROM kv").fetchone()   # holds a snapshot
        res = st.wal_checkpoint()
    finally:
        other.rollback()
        other.close()
    assert res["ok"] is False, res
    assert res["busy"] == 1, res
    assert res["wal_after"] > 0, res
    rows = _log(st, "wal_checkpoint_failed")
    assert rows, "a failed checkpoint must leave a line"
    row = rows[-1]
    assert row["ok"] is False and row["busy"] == 1, row
    assert "held the database" in row["why"], row
    assert "WAL is still" in row["why"], row
    # and the same facts are in the returned result, so a caller can act
    assert "held the database" in res["why"], res["why"]


def test_a_sqlite_error_is_a_result_not_an_exception(tmp_path, monkeypatch):
    # THE CHECKPOINT HAS ITS OWN CONNECTION, so the error has to come from
    # that connection to be the real case (main 12-17).
    import solus.store as store_mod
    st = _fill(Store(str(tmp_path)))
    real = sqlite3.connect

    def failing(path, *a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store_mod.sqlite3, "connect", failing)
    res = st.wal_checkpoint()
    monkeypatch.setattr(store_mod.sqlite3, "connect", real)
    assert res["ok"] is False, res
    assert "disk I/O error" in res["err"], res
    row = _log(st, "wal_checkpoint_failed")[-1]
    assert "disk I/O error" in row["why"], row


def test_the_checkpoint_does_not_use_the_app_connection(tmp_path):
    # THE MECHANISM, PINNED: every writer shares one connection behind one
    # lock, so a checkpoint on it stalls the writer for the whole busy
    # timeout. The checkpoint must not touch st.db at all.
    st = _fill(Store(str(tmp_path)))

    class Watched:
        def __init__(self, real):
            self.real, self.used = real, 0

        def __getattr__(self, name):
            self.used += 1
            return getattr(self.real, name)

    st.db = Watched(st.db)
    res = st.wal_checkpoint()
    assert res["ok"] is True, res
    assert st.db.used == 0, "the checkpoint used the app's connection"


def test_a_held_write_transaction_cannot_block_the_checkpoint(tmp_path):
    # THE LIVE SHAPE: a write transaction held open across an await used to
    # make the checkpoint wait for it, holding the app's lock while it did.
    # On its own connection it gives up in busy_ms and says busy.
    import threading
    st = _fill(Store(str(tmp_path)))
    held = threading.Event()
    release = threading.Event()

    def holder():
        with st.db:                       # BEGIN, held open
            st.db.execute("INSERT INTO kv (k, v) VALUES ('held','1')")
            held.set()
            release.wait(5)

    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)
    try:
        t0 = time.time()
        res = st.wal_checkpoint()
        took = time.time() - t0
    finally:
        release.set()
        t.join(5)
    assert took < 2.0, took
    assert res["ok"] is False and res["busy"] == 1, res


def test_a_checkpoint_cannot_stall_a_writer_for_seconds(tmp_path):
    # MEASURED BEFORE THE FIX: 2,997.7 ms for an ordinary kv write while a
    # reader held a snapshot (p50 0.7 ms). On its own connection with a
    # 250 ms busy timeout the same write waits ~340 ms at worst.
    import threading
    st = _fill(Store(str(tmp_path)))
    other = sqlite3.connect(os.path.join(str(tmp_path), "solus.db"),
                            timeout=5.0)
    other.execute("BEGIN")
    other.execute("SELECT count(*) FROM kv").fetchone()
    worst = [0.0]
    stop = threading.Event()

    def writer():
        while not stop.is_set():
            t0 = time.perf_counter()
            st.kv_set("alive_ts", str(time.time()))
            worst[0] = max(worst[0], (time.perf_counter() - t0) * 1000)
            time.sleep(0.02)

    w = threading.Thread(target=writer)
    w.start()
    try:
        for _ in range(3):
            st.wal_checkpoint()
            time.sleep(0.05)
    finally:
        stop.set()
        w.join(5)
        other.rollback()
        other.close()
    assert worst[0] < 1500, f"a write waited {worst[0]:.0f} ms"


def test_a_checkpoint_that_waited_says_so(tmp_path):
    st = _fill(Store(str(tmp_path)))
    other = sqlite3.connect(os.path.join(str(tmp_path), "solus.db"),
                            timeout=5.0)
    other.execute("BEGIN")
    other.execute("SELECT count(*) FROM kv").fetchone()
    try:
        res = st.wal_checkpoint()
    finally:
        other.rollback()
        other.close()
    assert res["busy"] == 1, res
    rows = _log(st, "wal_checkpoint_waited")
    assert rows, "a checkpoint that waited must say how long"
    assert rows[-1]["took_ms"] >= 100, rows[-1]
    assert _log(st, "wal_checkpoint_failed")[-1]["took_ms"] >= 100


def test_the_environment_is_measured_not_assumed(tmp_path):
    env = wal_env(str(tmp_path))
    assert env["dir_free_mb"] is not None, env
    assert env["dir_total_mb"] is not None, env
    assert env["shm_total_mb"] is not None or env["shm_error"], env
    # a failed checkpoint names both filesystems it could have run out of
    why = wal_problem({"ok": False, "busy": 0, "log_pages": 1000,
                       "checkpointed": 0, "wal_after": 4 * 1024 * 1024,
                       "env": env, "err": ""})
    assert "0 of 1000 WAL pages" in why, why
    assert "WAL is still 4096.0 KB" in why, why
    assert "data dir's filesystem" in why, why
    assert "/dev/shm" in why, why


def test_an_unmeasurable_environment_says_so_instead_of_healthy(tmp_path):
    # a check that cannot measure must not read as a pass
    why = wal_problem({"ok": False, "busy": 1, "log_pages": -1,
                       "checkpointed": -1, "wal_after": 0,
                       "env": {"dir_free_mb": None,
                               "dir_error": "OSError: gone",
                               "shm_total_mb": None,
                               "shm_error": "OSError: no /dev/shm"},
                       "err": ""})
    assert "cannot be measured" in why, why


def test_the_checkpoint_loop_is_registered_and_runs(tmp_path, monkeypatch):
    # A LOOP NOBODY REGISTERED IS A FEATURE THAT NEVER RUNS: the registry is
    # what the stall watcher reads, so a checkpoint loop missing from it could
    # die in silence - the same class of hole as the WAL itself.
    assert "wal" in loops.LOOPS, sorted(loops.LOOPS)
    import solus.store as store_mod
    monkeypatch.setattr(store_mod, "WAL_CHECKPOINT_PERIOD_S", 0.05)
    monkeypatch.setattr(store_mod, "WAL_CHECKPOINT_FIRST_DELAY_S", 0.05)
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    _fill(app.store, 60)

    async def go():
        import asyncio
        app._stopping = False
        task = asyncio.create_task(app._wal_loop())
        await asyncio.sleep(0.25)
        app._stopping = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    try:
        run(go())
    finally:
        srv.stop()
    assert _log(app.store, "wal_checkpoint"), "the loop must run a checkpoint"
    assert loops.beats(app).get("wal"), "the loop must beat"


def test_every_wrapped_loop_has_a_function_behind_it(tmp_path):
    # THE HOLE GATE 3 FOUND (main 12-17): the loop list is built with
    # `if spec.get("wrapped") and name in _fns`, so a loop in the registry
    # with no function in the table was silently never started - while
    # loops.LOOPS still said it existed and the loop's own test passed by
    # calling the function by hand. Nothing asserted the two agreed.
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        fns = app._loop_functions()
        assert app._loop_table_problems(fns) == {"no_function": [],
                                                 "no_entry": []}, \
            app._loop_table_problems(fns)
        app._loop_table_or_raise(fns)          # does not raise
    finally:
        srv.stop()


def test_a_wrapped_loop_with_no_function_is_a_boot_failure(tmp_path):
    # RED IT THE WAY GATE 3 DID: drop the entry and the boot must fail,
    # naming the loop, instead of starting everything except that one.
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        fns = dict(app._loop_functions())
        del fns["wal"]
        assert app._loop_table_problems(fns)["no_function"] == ["wal"]
        try:
            app._loop_table_or_raise(fns)
        except RuntimeError as e:
            assert "wal" in str(e), str(e)
        else:
            raise AssertionError("a wrapped loop with no function must fail")
    finally:
        srv.stop()


def test_a_function_with_no_wrapped_entry_is_a_boot_failure(tmp_path):
    # the other direction: dead code that looks like a loop
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        fns = dict(app._loop_functions())
        fns["not_a_loop"] = lambda: None
        assert app._loop_table_problems(fns)["no_entry"] == ["not_a_loop"]
        try:
            app._loop_table_or_raise(fns)
        except RuntimeError as e:
            assert "not_a_loop" in str(e), str(e)
        else:
            raise AssertionError("a function with no wrapped entry must fail")
    finally:
        srv.stop()


def test_the_boot_path_checks_the_table_before_it_starts_loops():
    # a source pin: the check is only worth having if boot runs it, and the
    # loop list is built right after it
    import inspect
    from solus import agent as agent_mod
    src = inspect.getsource(agent_mod.Solus.run_forever)
    assert "_loop_table_or_raise(self._loop_functions())" in src, src[:200]
    assert src.index("_loop_table_or_raise") < src.index("_loop_supervisor(")
