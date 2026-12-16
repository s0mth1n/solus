"""One connection, two writers: no deadlock, no lost row, and execute is
guarded by the store's lock.

_GUARDEDDB holds one RLock for every execute, so a slow write does block
another thread's write for its duration - that is the design (one lock
serializes access so async work can move off the event loop), not a defect.

What these pin, each separately:

- test_execute_takes_the_guard_lock: the lock is the thing doing the work.
  The test holds the lock itself and asserts a second thread's execute does
  NOT get through until it is released. This is the one that bites if the
  lock is removed from execute (gate 2's mutation, 12-17).
- the other two pin what a lock can get wrong: deadlocking, and losing or
  interleaving the second writer's row. They would pass on sqlite3's own
  serialization of one connection even with no lock here, so they are named
  for what they hold and not for the lock.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))

from solus.store import Store  # noqa: E402


def test_a_blocked_write_lands_and_does_not_interleave(tmp_path):
    st = Store(str(tmp_path))
    order = []

    def first():
        with st.db:                     # the lock is held for the whole block
            st.db.execute("CREATE TABLE IF NOT EXISTS t (k TEXT, v TEXT)")
            order.append("first-start")
            time.sleep(0.4)
            st.db.execute("INSERT INTO t VALUES (?,?)", ("a", "1"))
            order.append("first-end")

    def second():
        time.sleep(0.1)
        order.append("second-try")
        st.db.execute("INSERT INTO t VALUES (?,?)", ("b", "2"))
        st.db.commit()
        order.append("second-done")

    a = threading.Thread(target=first)
    b = threading.Thread(target=second)
    a.start()
    b.start()
    a.join(10)
    b.join(10)
    assert not a.is_alive() and not b.is_alive(), f"deadlock: {order}"
    rows = [r[0] for r in st.db.execute("SELECT k FROM t ORDER BY k").fetchall()]
    assert rows == ["a", "b"], rows
    # both rows are there and neither writer's work was interleaved into
    # the other's. This is a statement about the connection, not about the
    # lock: sqlite3 serializes one connection whether or not _GuardedDB
    # holds anything. The lock's own test is below.
    assert order.index("first-end") < order.index("second-done"), order


def test_many_writers_from_two_threads_all_land(tmp_path):
    st = Store(str(tmp_path))
    st.db.execute("CREATE TABLE IF NOT EXISTS w (n INTEGER)")
    st.db.commit()
    errors = []

    def writer(base):
        try:
            for i in range(25):
                st.db.execute("INSERT INTO w VALUES (?)", (base + i,))
                st.db.commit()
        except Exception as e:          # noqa: BLE001 - reported below
            errors.append(e)

    ts = [threading.Thread(target=writer, args=(0,)),
          threading.Thread(target=writer, args=(100,))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert not errors, errors
    n = st.db.execute("SELECT COUNT(*) FROM w").fetchone()[0]
    assert n == 50, f"lost writes: {n} of 50"


def test_execute_takes_the_guard_lock(tmp_path):
    """The lock, and only the lock: hold it here, and a second thread's
    execute must not get through until it is released. Remove the lock from
    _GuardedDB.execute and this reds - which is the mutation gate 2 ran on
    the first version of this file (12-17) and it passed, because none of
    those assertions depended on the lock at all."""
    st = Store(str(tmp_path))
    done = threading.Event()
    st.db.execute("CREATE TABLE IF NOT EXISTS g (n INTEGER)")
    st.db.commit()

    def writer():
        # execute ONLY: commit takes the same lock, so a writer that commits
        # would be blocked by that even with the lock gone from execute, and
        # the test would pass on the mutation it exists to catch
        st.db.execute("INSERT INTO g VALUES (1)")
        done.set()

    st.db._lock.acquire()
    t = threading.Thread(target=writer)
    t.start()
    try:
        assert not done.wait(0.4), (
            "execute ran while the guard lock was held by someone else")
    finally:
        st.db._lock.release()
    assert done.wait(5), "the write never got through after the release"
    t.join(5)
    st.db.commit()
    assert st.db.execute("SELECT COUNT(*) FROM g").fetchone()[0] == 1
