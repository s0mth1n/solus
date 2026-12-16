"""Two writers, one connection: the second waits, and it does get through.

_GUARDEDDB holds one RLock for every execute, so a slow write blocks another
thread's write for its duration - that is the design (one lock serializes
access so async work can move off the event loop), not a defect. What has to
hold is the two things a lock can get wrong: it must not deadlock, and it
must not lose or corrupt the second writer's row. Both are pinned here,
because nothing proved either before (12-17).

The counter added on 12-17 wraps the raw call inside that lock rather than
adding a lock of its own, so it cannot make the wait longer than the write.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))

from solus.store import Store  # noqa: E402


def test_a_blocked_write_lands_once_the_first_finishes(tmp_path):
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
    # the second writer waited for the first rather than interleaving: the
    # order is the evidence, and it is what makes the lock worth having
    assert order.index("second-try") < order.index("first-end"), order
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
