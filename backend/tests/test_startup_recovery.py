"""Crash-free startup: a damaged database is set aside, not a crash loop."""
import os

from stick.store import Store


def test_garbage_db_is_set_aside_and_store_starts_clean(tmp_path):
    d = str(tmp_path)
    with open(os.path.join(d, "solus.db"), "wb") as f:
        f.write(b"this is not a sqlite file" * 100)
    st = Store(d)
    assert st.recovered_from and os.path.exists(st.recovered_from)
    assert st.recovered_from.startswith(os.path.join(d, "solus.db.corrupt-"))
    st.remember("fact", "works after recovery", status="confirmed", source="t")
    assert st.db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] > 0
    st.close()
    st2 = Store(d)                      # the next boot is a normal one
    assert st2.recovered_from is None
    st2.close()


def test_healthy_db_is_untouched(tmp_path):
    st = Store(str(tmp_path))
    assert st.recovered_from is None
    st.close()
    assert not [n for n in os.listdir(tmp_path) if "corrupt" in n]


def _filled(d):
    st = Store(d)
    for i in range(300):
        st.remember("fact", f"fact number {i} " + "x" * 200, status="confirmed",
                    source="t")
    st.db.commit()
    st.close()


def test_truncated_db_opens_or_is_set_aside_never_crashes(tmp_path):
    d = str(tmp_path)
    _filled(d)
    p = os.path.join(d, "solus.db")
    size = os.path.getsize(p)
    with open(p, "r+b") as f:
        f.truncate(size // 2)
    st = Store(d)                       # must not raise
    # THE NAME PROMISES ONE OF TWO OUTCOMES, SO SAY WHICH (#167): the store
    # opened and answered, or the damaged file was set aside. A store that
    # did neither used to pass, because the only check was "no exception".
    try:
        st.db.execute("SELECT count(*) FROM memory").fetchone()
        opened = True
    except Exception:
        opened = False
    aside = bool(st.recovered_from)
    st.close()
    assert opened or aside, (
        "the truncated store neither opened nor was set aside")
    # WHAT THIS TEST GUARDS, SAID PLAINLY (#167): on this box SQLite opens a
    # half-truncated database and answers, so the branch below is the one
    # that runs and the one this test pins - a truncation that started
    # raising or losing the store reds here. The set-aside path is guarded
    # by test_zeroed_header_is_set_aside, which produces damage SQLite cannot
    # open and asserts recovered_from. If a box ever takes the set-aside
    # branch here, the assert below says so instead of passing quietly.
    assert opened, (
        "this box set the truncated store aside rather than opening it: "
        "check recovered_from here before trusting the branch this test "
        "pins")


def test_zeroed_header_is_set_aside(tmp_path):
    d = str(tmp_path)
    _filled(d)
    p = os.path.join(d, "solus.db")
    with open(p, "r+b") as f:
        f.write(b"\x00" * 200)
    st = Store(d)
    assert st.recovered_from
    st.close()


def test_stale_wal_and_shm_files_do_not_block_start(tmp_path):
    d = str(tmp_path)
    _filled(d)
    open(os.path.join(d, "solus.db-wal"), "wb").write(b"junk" * 100)
    open(os.path.join(d, "solus.db-shm"), "wb").write(b"junk" * 100)
    st = Store(d)
    st.db.execute("SELECT 1").fetchone()
    st.close()
    # THE JUNK IS THE POINT (#167): a store that opened while leaving the
    # stale files in place would pass the call above and pay for it on every
    # start after this one.
    for name in ("solus.db-wal", "solus.db-shm"):
        path = os.path.join(d, name)
        if os.path.exists(path):
            with open(path, "rb") as fh:
                assert b"junk" not in fh.read(), name + " was left as it was"
