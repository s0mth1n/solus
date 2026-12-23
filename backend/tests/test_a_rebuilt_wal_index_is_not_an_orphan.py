"""A -shm removed under a connection is not a lost write (#406).

The worker process opens its own Store on the app's database and closes it
when the job ends. SQLite treats that close as the last one - the app's
connection is idle and holds no lock - and deletes the -shm. The app's
descriptor for it now points at a deleted file, `orphaned()` says the store's
files were removed, and `_reopen` copies an INTACT -wal into orphans/ and
opens a fresh pair.

That is what the box recorded four times (Dec 16 22:04:56, Dec 17 06:13:04,
Dec 18 20:18:45, Dec 18 21:50:27) and what the VPS core-dumped on: a 0-byte
`solus.db-wal` beside a populated `-shm` is a crash, a clean stop leaves
neither. The -wal was never the file that moved.

Two facts decide this file:

- the frames are in the -wal, which is untouched, and SQLite rebuilds the
  wal-index from it - so the write is not lost and the repair was for a fault
  that was not there;
- the verdict must be read the same way by both producers of it. The write
  path scans descriptors and gets `deleted`/`replaced` beside `targets`; the
  alive loop's verdict carries `targets`, which is the field every producer
  sets. Reading a key only one of them supplies makes the same files an
  orphan on one path and nothing on the other (#406's part 1 gap).
"""
import os
import sqlite3

from stick.store import Store


def _log_lines(data_dir):
    path = os.path.join(str(data_dir), "log.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return fh.read().splitlines()


def _events(data_dir, event):
    return [ln for ln in _log_lines(data_dir) if f'"event": "{event}"' in ln]


def _orphans(data_dir):
    d = os.path.join(str(data_dir), "orphans")
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


def _visible(data_dir, key):
    """What any other process sees, read the way health reads."""
    con = sqlite3.connect(
        "file:%s?mode=ro" % os.path.join(str(data_dir), "solus.db"),
        uri=True, timeout=2)
    try:
        row = con.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    finally:
        con.close()
    return None if row is None else str(row[0])


def _unlink(data_dir, suf):
    p = os.path.join(str(data_dir), "solus.db" + suf)
    assert os.path.exists(p), "the fixture has no " + suf + " to remove"
    os.unlink(p)


def test_a_rebuilt_wal_index_is_not_a_lost_write(tmp_path):
    """The incident's exact state, and the write after it is not repaired.

    Red on main (cfd12fb8): the store logs store_orphaned/store_reopened and
    replaces its connection, because the -shm moved. Nothing was lost: the
    -wal still holds every frame and another process reads the row this test
    wrote.
    """
    st = Store(str(tmp_path))
    st.kv_set("before", "1")
    guarded, raw = st.db, st.db._raw
    _unlink(tmp_path, "-shm")
    st.kv_set("after", "2")
    assert st.db is guarded and st.db._raw is raw, (
        "the store reconnected over a -shm it can rebuild: that reopen is the "
        "window the SIGBUS came through")
    assert _events(tmp_path, "store_wal_index_rebuilt"), (
        "the rebuilt wal-index was adopted without a line: the next reader "
        "cannot tell it from a store that was never touched")
    assert not _events(tmp_path, "store_reopened"), (
        "a -shm that SQLite rebuilds was repaired as if the -wal were gone")
    assert not _orphans(tmp_path), (
        "an orphan copy was kept for a WAL that is still there: " +
        str(_orphans(tmp_path)))
    assert _visible(tmp_path, "after") == "2", (
        "the row written after the -shm moved is invisible to another "
        "process, so adopting the new index lost a write")
    st.close()


def test_a_lost_wal_is_still_repaired_and_kept(tmp_path):
    """The half that stays fatal: a -wal that moved really did take frames."""
    st = Store(str(tmp_path))
    st.kv_set("before", "1")
    _unlink(tmp_path, "-wal")
    st.kv_set("after", "2")
    assert _events(tmp_path, "store_orphaned"), (
        "a lost -wal was treated as a rebuilt index, so the frames nobody can "
        "see were never recorded")
    assert _events(tmp_path, "store_reopened"), (
        "a lost -wal did not reconnect the store")
    kept = [n for n in _orphans(tmp_path) if not n.endswith(".json")]
    assert kept, ("the frames in the lost -wal were not kept anywhere")
    assert _visible(tmp_path, "after") == "2", (
        "the row written after the reconnect is invisible to another process")
    st.close()


def test_a_replaced_database_is_still_repaired(tmp_path):
    """The other side that stays fatal: the database itself moved."""
    st = Store(str(tmp_path))
    st.kv_set("before", "1")
    db = os.path.join(str(tmp_path), "solus.db")
    copy = db + ".copy"
    with open(db, "rb") as fh:
        body = fh.read()
    with open(copy, "wb") as fh:
        fh.write(body)
    os.replace(copy, db)
    st.kv_set("after", "2")
    assert _events(tmp_path, "store_reopened"), (
        "a replaced database was adopted instead of repaired")
    assert _visible(tmp_path, "after") == "2", (
        "the row written after the reconnect is invisible to another process")
    st.close()


def test_the_verdict_is_read_from_targets_which_every_producer_sets(tmp_path):
    """A verdict carrying only `targets` classifies exactly like a full scan.

    The alive loop's verdict and the sentence test's fake both carry `targets`
    and nothing else; the write path's scan also carries `deleted` and
    `replaced`. A rule that read those keys would call the wal-only case
    harmless on one path and fatal on the other, which is the divergence
    #406's part 1 was left red on.
    """
    st = Store(str(tmp_path))
    st.kv_set("before", "1")
    base = os.path.join(str(tmp_path), "solus.db")
    cases = {
        base + "-shm": True,
        base + "-wal": False,
        base: False,
        base + "-journal": False,
    }
    for target, adoptable in cases.items():
        bare = {"targets": [target]}
        full = {"targets": [target], "deleted": [target], "replaced": []}
        assert st.wal_index_only(bare) is adoptable, (target, "targets only")
        assert st.wal_index_only(full) is adoptable, (target, "full scan")
        assert st.adopt_rebuilt_wal_index(bare) is adoptable, target
    both = {"targets": [base + "-shm", base + "-wal"]}
    assert st.wal_index_only(both) is False, (
        "a verdict naming the -wal as well as the -shm was adopted, so a real "
        "loss would be carried on from")
    st.close()


# ---------------------------------------------------------------------------
# The two producers of the verdict, driven through the alive loop itself.
#
# #406's part 1 was left red on
# test_orphan_sentence.py::test_the_line_names_the_checkpoint_period_it_can_prove
# with targets=["solus.db-wal"]: the adoption did not happen on the alive path.
# A wal-only verdict is NOT what the adoption handles - a lost -wal is a real
# loss and keeps today's repair - so the only way that case can go quiet is if
# the loop reads a field the write path's scan supplies and this verdict does
# not. These two passes pin both answers at the producer that was red.
# ---------------------------------------------------------------------------
from test_core import make_app, run, _texts       # noqa: E402


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 4,
                               "memory": [{"content": "NOTHING"}] * 4,
                               "quick": [{"content": "ok"}] * 4})


def _one_pass(app, verdict, reopened):
    """Run the alive loop exactly once with the store's own verdict replaced."""
    app.store.orphaned = lambda: verdict
    app.store.reopen = lambda why="": (reopened.append(why),
                                       {"ok": True, "err": ""})[1]

    def beat(name):
        app._stopping = True          # one pass, then the loop exits

    app._beat = beat
    run(app._alive_loop())


def test_the_alive_loop_repairs_a_lost_wal_it_is_told_about(tmp_path):
    """A wal-only verdict still takes the whole orphan branch.

    This is the shape #406's part 1 was red on. It carries `targets` and
    nothing else, as the loop's own producer does, and it must still be
    reported and repaired.
    """
    app, srv = _app(tmp_path)
    wal = os.path.join(app.store.data_dir, "solus.db-wal")
    reopened = []
    _one_pass(app, {"targets": [wal]}, reopened)
    srv.stop()
    assert reopened, ("the alive loop carried on from a lost -wal: the frames "
                      "in it are in nobody's view")
    texts = _texts(app)
    assert texts and "lost the files it was writing to" in texts[-1], texts


def test_the_alive_loop_does_not_repair_a_rebuilt_wal_index(tmp_path):
    """A -shm-only verdict is adopted, and nothing is said or reopened."""
    app, srv = _app(tmp_path)
    shm = os.path.join(app.store.data_dir, "solus.db-shm")
    reopened = []
    _one_pass(app, {"targets": [shm]}, reopened)
    srv.stop()
    assert not reopened, ("the alive loop reopened the store over a -shm "
                          "SQLite rebuilds from an intact -wal")
    assert not _texts(app), ("he was told a write was lost for a rebuilt "
                             "wal-index: " + str(_texts(app)))
