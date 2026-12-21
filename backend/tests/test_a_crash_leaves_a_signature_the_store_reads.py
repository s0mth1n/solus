"""The files a crash leaves, read at open, and said once (#406).

Four SIGBUS core dumps on the VPS agree on one thing and nothing else: a
0-byte `solus.db-wal` beside a populated `-shm` (32768). Three clean runs at
the same commit on the same box left `solus.db` at 512000 with no `-wal` and
no `-shm` at all. So the pair is a crash's own footprint, and it is readable
from the directory before SQLite opens anything.

The mechanism behind the crash is NOT established - a worker's close was
measured not to remove the files in nine constructions on this bench - so this
detects the state and says so. It repairs nothing and it refuses nothing: a
crash is exactly when the app has to keep answering.
"""
import os

from solus.store import Store


def _closed_store(tmp_path):
    """A store that was opened and closed cleanly: no -wal, no -shm."""
    st = Store(str(tmp_path))
    st.kv_set("before", "1")
    st.close()
    for suf in ("-wal", "-shm"):
        p = os.path.join(str(tmp_path), "solus.db" + suf)
        if os.path.exists(p):
            os.unlink(p)


def _log_lines(data_dir):
    path = os.path.join(str(data_dir), "log.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return fh.read().splitlines()


def test_the_pair_the_crashes_left_is_named_at_open(tmp_path):
    """The crash's own footprint is read before the database is opened.

    Red on main (cfd12fb8): nothing reads the pair, so the store opens, works,
    and says nothing at all about the process that died.
    """
    from solus.store import crash_signature
    _closed_store(tmp_path)
    db = os.path.join(str(tmp_path), "solus.db")
    with open(db + "-wal", "wb"):
        pass                                   # 0 bytes, as the crash left it
    with open(db + "-shm", "wb") as fh:
        fh.write(b"\0" * 32768)
    got = crash_signature(str(tmp_path))
    assert got == {"db": os.path.getsize(db), "wal": 0, "shm": 32768}, got
    st = Store(str(tmp_path))
    assert st.crash_signature, (
        "the store opened on a crash's footprint and did not read it")
    assert [ln for ln in _log_lines(tmp_path)
            if '"event": "store_crash_signature"' in ln], (
        "the crash footprint was read but never written down, so nothing that "
        "reads the log afterwards can see it")
    st.close()


def test_a_clean_stop_has_no_signature(tmp_path):
    """The other half of the measurement: a clean stop leaves neither file."""
    from solus.store import crash_signature
    _closed_store(tmp_path)
    assert crash_signature(str(tmp_path)) == {}, (
        "a clean stop was reported as a crash")
    st = Store(str(tmp_path))
    assert st.crash_signature == {}
    st.close()


def test_a_wal_with_frames_in_it_is_not_the_crash_footprint(tmp_path):
    """A populated -wal is the opposite case: writes nobody has checkpointed."""
    from solus.store import crash_signature
    _closed_store(tmp_path)
    db = os.path.join(str(tmp_path), "solus.db")
    with open(db + "-wal", "wb") as fh:
        fh.write(b"frames" * 100)
    with open(db + "-shm", "wb") as fh:
        fh.write(b"\0" * 32768)
    assert crash_signature(str(tmp_path)) == {}, (
        "a -wal with frames in it was read as the crash's empty one")


def test_an_inspection_does_not_claim_the_crash(tmp_path):
    """--status and friends open read-only; the signature is the writer's."""
    _closed_store(tmp_path)
    db = os.path.join(str(tmp_path), "solus.db")
    with open(db + "-wal", "wb"):
        pass
    with open(db + "-shm", "wb") as fh:
        fh.write(b"\0" * 32768)
    st = Store(str(tmp_path), read_only=True)
    assert st.crash_signature == {}
    st.close()


# ---------------------------------------------------------------------------
# Said once, through the loop that talks to him.
# ---------------------------------------------------------------------------
from test_core import make_app, run, _texts       # noqa: E402


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 4,
                               "memory": [{"content": "NOTHING"}] * 4,
                               "quick": [{"content": "ok"}] * 4})


def _one_pass(app):
    def beat(name):
        app._stopping = True          # one pass, then the loop exits

    app._beat = beat
    run(app._alive_loop())


def test_he_hears_the_crash_once_and_only_once(tmp_path):
    """The signature is said on the first pass and not again.

    Red on main: the loop has nothing to say about it, so `_texts(app)` is
    empty and the assertion below fails with the list it got.
    """
    app, srv = _app(tmp_path)
    app.store.crash_signature = {"db": 512000, "wal": 0, "shm": 32768}
    _one_pass(app)
    texts = _texts(app)
    srv.stop()
    # THE WHOLE SENTENCE, NOT A PHRASE FROM THE MIDDLE (gate 7, 12-17): the
    # causal half - "which is what a crash leaves" - was measurably too strong
    # and this is what pins the replacement. A substring assertion stayed green
    # through the change; this one reds on the old wording.
    assert texts and texts[-1] == (
        "My last run died without closing the database. It left the "
        "write-ahead log empty beside a full index, which a clean stop does "
        "not leave. Nothing is being repaired, and I cannot tell from here "
        "what that run was doing when it died."), texts
    said = len(texts)
    app._stopping = False
    _one_pass(app)
    assert len(_texts(app)) == said, (
        "the crash was announced again on a later pass: " + str(_texts(app)))
