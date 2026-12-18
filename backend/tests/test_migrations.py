"""The store moves forward a version without losing anything: an old-shaped
database through every migration, a failure that leaves it where it was, a
newer store that refuses to open, the backup, and the one way down.

The old database here is built by hand from the shape a pre-migration build
wrote (a tasks table without the newer columns, no version recorded), then
opened by the real Store.
"""
import os
import re
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus import migrations as M
from solus.store import Store, SCHEMA
from test_core import turns_called  # noqa: E402

OLD_SCHEMA = """
CREATE TABLE messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL,
  role TEXT NOT NULL, content TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL,
  created REAL NOT NULL);
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
  prompt TEXT, status TEXT NOT NULL DEFAULT 'queued',
  created REAL NOT NULL, result TEXT);
CREATE TABLE memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'confirmed', text TEXT NOT NULL,
  ts REAL NOT NULL, source TEXT);
CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


def _old_db(tmp_path, *, done=2, queued=1):
    """A real old-shaped database with rows in it, at no version at all."""
    data = tmp_path / "data"
    (data / "backups").mkdir(parents=True)
    path = data / "solus.db"
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA)
    for i in range(5):
        con.execute("INSERT INTO messages(session, role, content, ts) "
                    "VALUES ('main', 'user', ?, 1.0)", (f"old message {i}",))
    for i in range(done):
        con.execute("INSERT INTO tasks(title, prompt, status, created) "
                    "VALUES (?, 'p', 'done', 1.0)", (f"done task {i}",))
    for i in range(queued):
        con.execute("INSERT INTO tasks(title, prompt, status, created) "
                    "VALUES (?, 'p', 'queued', 1.0)", (f"queued task {i}",))
    con.execute("INSERT INTO memory(kind, text, ts) VALUES "
                "('fact', 'he likes tea', 1.0)")
    con.commit()
    assert con.execute("PRAGMA user_version").fetchone()[0] == 0
    con.close()
    return str(data), str(path)


def test_an_old_store_upgrades_through_every_migration_with_its_rows(
        tmp_path):
    data, path = _old_db(tmp_path)
    assert M.version(sqlite3.connect(path)) == 0
    store = Store(data)
    try:
        # the version is the current one, and every migration ran in order
        assert M.version(store.db) == M.CURRENT
        applied = [m["version"] for m in store.migration["applied"]]
        assert applied == [m.version for m in M.MIGRATIONS]
        # its rows are all still there
        assert store.db.execute(
            "SELECT count(*) FROM messages").fetchone()[0] == 5
        assert store.db.execute(
            "SELECT count(*) FROM tasks").fetchone()[0] == 3
        assert store.db.execute(
            "SELECT text FROM memory").fetchone()[0] == "he likes tea"
        # and the migrations did their backfills on the old rows
        done = store.db.execute(
            "SELECT count(*) FROM tasks WHERE status='done' AND "
            "delivered=1").fetchone()[0]
        assert done == 2
        acked = store.db.execute(
            "SELECT count(*) FROM tasks WHERE ack_sent=1").fetchone()[0]
        assert acked == 3
        # a data migration took a verified backup and said where it is
        assert store.migration["backup"]
        assert os.path.exists(store.migration["backup"])
        probe = sqlite3.connect(store.migration["backup"])
        try:
            assert probe.execute("PRAGMA integrity_check").fetchone()[0] \
                == "ok"
            # the backup is the shape *before* the data migration
            assert probe.execute(
                "SELECT count(*) FROM tasks WHERE status='done'").fetchone()[0] \
                == 2
        finally:
            probe.close()
    finally:
        store.close()


def test_the_second_open_has_nothing_to_do(tmp_path):
    data, _path = _old_db(tmp_path)
    Store(data).close()
    again = Store(data)
    try:
        assert again.migration["applied"] == []
        assert again.migration["from"] == M.CURRENT
    finally:
        again.close()


def test_a_failing_migration_leaves_the_store_where_it_was(tmp_path,
                                                           monkeypatch):
    data, path = _old_db(tmp_path)
    # a migration that fails after it has already written something
    nxt = M.CURRENT + 1
    bad = M.Migration(nxt, "broken",
                      lambda db, schema="": (_ for _ in ()).throw(
                          RuntimeError("boom")))
    monkeypatch.setattr(M, "MIGRATIONS", M.MIGRATIONS + [bad])
    monkeypatch.setattr(M, "CURRENT", nxt)
    with pytest.raises(M.MigrationError) as ei:
        Store(data)
    e = ei.value
    assert e.version == nxt and e.name == "broken"
    assert "boom" in str(e)
    assert f"still at version {nxt - 1}" in str(e)     # the plain line
    # the database is readable and at the version it had reached
    con = sqlite3.connect(path)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == nxt - 1
        assert con.execute("SELECT count(*) FROM messages").fetchone()[0] == 5
    finally:
        con.close()


def test_a_newer_store_refuses_to_open_with_a_plain_line(tmp_path):
    data, path = _old_db(tmp_path)
    con = sqlite3.connect(path)
    con.execute(f"PRAGMA user_version={M.CURRENT + 5}")
    con.commit()
    con.close()
    with pytest.raises(M.TooNew) as ei:
        Store(data)
    line = str(ei.value)
    assert f"schema version {M.CURRENT + 5}" in line
    assert f"this build knows {M.CURRENT}" in line
    assert "will not touch it" in line
    # and it was not touched: still the newer version, rows intact
    con = sqlite3.connect(path)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == \
            M.CURRENT + 5
        assert con.execute("SELECT count(*) FROM messages").fetchone()[0] == 5
    finally:
        con.close()


def test_the_last_migration_can_be_undone_and_no_further(tmp_path):
    data, path = _old_db(tmp_path)
    store = Store(data)
    try:
        assert M.version(store.db) == M.CURRENT
        res = M.downgrade(store.db, path, data)
        assert res["from"] == M.CURRENT and res["to"] == M.CURRENT - 1
        # the newest migration is the one that comes back off, whatever it is
        # (this said "tasks.ack_sent" while that was the newest; migration 4
        # made it stale, and the name is now read from the list)
        assert res["undone"] == M.MIGRATIONS[-1].name
        assert os.path.exists(res["backup"])
        assert M.version(store.db) == M.CURRENT - 1
        # one more step needs a restore, and says so
        with pytest.raises(M.NeedRestore) as ei:
            M.downgrade(store.db, path, data)
        assert "no down path" in str(ei.value)
        assert "Restore the database instead" in str(ei.value)
        # the rows never moved
        assert store.db.execute(
            "SELECT count(*) FROM messages").fetchone()[0] == 5
    finally:
        store.close()


def test_the_version_list_is_ordered_and_unique():
    versions = [m.version for m in M.MIGRATIONS]
    assert versions == sorted(versions)
    assert len(set(versions)) == len(versions)
    assert versions == list(range(1, M.CURRENT + 1))
    # the newest migration has a way down, and downgrade refuses to take a
    # second step whatever down paths an older migration happens to carry:
    # migration 3 kept its own for the build where it was the newest, and the
    # guard in downgrade - not the absence of a down path - is what makes one
    # step the most any undo can take.
    assert M.MIGRATIONS[-1].down is not None


def test_describe_lists_every_migration():
    rows = M.describe()
    assert len(rows) == M.CURRENT
    assert rows[0]["version"] == 1 and rows[0]["what"]
    assert rows[-1]["has_down"] is True


# ---------------------------------------------------------------------------
# THE LIVE CASE (12-16): his store was already at this build's schema version
# when a column was added to SCHEMA. pending() was empty, CREATE TABLE IF NOT
# EXISTS left the existing table alone, so tasks.depth never arrived and every
# turn died in task_create with "table tasks has no column named depth". The
# version cannot answer which columns a store has; only the table can.

TASKS_BEFORE_DEPTH = """
CREATE TABLE tasks_old (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  origin_msg INTEGER,
  title TEXT NOT NULL,
  brief TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'running',
  files TEXT NOT NULL DEFAULT '[]',
  result TEXT,
  result_kind TEXT NOT NULL DEFAULT 'result',
  created REAL NOT NULL,
  finished REAL,
  delivered INTEGER NOT NULL DEFAULT 0,
  ack_sent INTEGER NOT NULL DEFAULT 0);
"""


def _store_at_current_version_without_depth(tmp_path):
    """A real store, reshaped so tasks is the pre-depth table while the
    database records the version this build writes - exactly the state his
    box was in."""
    data = tmp_path / "data"
    data.mkdir()
    st = Store(str(data))
    try:
        st.db.executescript(TASKS_BEFORE_DEPTH)
        st.db.execute(
            "INSERT INTO tasks_old (id, origin_msg, title, brief, created) "
            "SELECT id, origin_msg, title, brief, created FROM tasks")
        st.db.execute("DROP TABLE tasks")
        st.db.execute("ALTER TABLE tasks_old RENAME TO tasks")
        st.db.execute(f"PRAGMA user_version={M.CURRENT}")
        st.db.commit()
        have = {r[1] for r in st.db.execute("PRAGMA table_info(tasks)")}
        assert "depth" not in have, have
    finally:
        st.close()
    return str(data)


def test_a_store_already_at_this_version_gains_a_column_added_since(tmp_path):
    """The red that is live right now: the column arrives on open even though
    no numbered migration is pending, and a task can then be created with the
    depth it carries."""
    data = _store_at_current_version_without_depth(tmp_path)
    store = Store(data)
    try:
        have = {r[1] for r in store.db.execute("PRAGMA table_info(tasks)")}
        assert "depth" in have, have
        tid = store.task_create("a task", "a brief", None, 2)
        got = store.db.execute("SELECT depth FROM tasks WHERE id=?",
                               (tid,)).fetchone()
        assert got["depth"] == 2, dict(got)
    finally:
        store.close()


def test_a_store_at_this_schema_is_not_touched_at_all(tmp_path):
    """The other red: opening a store that is already the right shape runs no
    DDL. PRAGMA schema_version moves on any change to the schema, so an equal
    value before and after is the whole claim."""
    data = tmp_path / "data"
    data.mkdir()
    st = Store(str(data))
    before = st.db.execute("PRAGMA schema_version").fetchone()[0]
    st.close()
    st = Store(data)
    try:
        after = st.db.execute("PRAGMA schema_version").fetchone()[0]
        applied = st.migration["applied"]
    finally:
        st.close()
    assert after == before, "opening a current store changed its schema"
    assert applied == []


def test_a_column_that_cannot_be_added_is_named_at_boot(tmp_path, monkeypatch):
    """The backstop: when the column cannot be added, the store refuses to
    open and names it, instead of starting a process that fails every turn
    with "table tasks has no column named depth"."""
    data = _store_at_current_version_without_depth(tmp_path)
    monkeypatch.setattr(M, "add_missing_columns", lambda db, schema: [])
    with pytest.raises(Exception) as caught:
        Store(data)
    assert "tasks.depth" in str(caught.value), caught.value


def _trace_lines(app) -> list:
    try:
        with open(app._log_path, encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return []


def _assert_the_fast_delegate_acked_him(app) -> None:
    """The ack the product gives on a fast delegate, named by its emitter.

    `assert app.tg.reacts` is not enough: a reaction from any other path
    satisfies it, and gate 3 showed that removing the two reaction sites the
    fast-delegate path *looked* like it used left the list populated (8-26).
    So this names the path and the emitter: the trace holds fast_delegate for
    this turn, and a work_started reaction was traced with
    site="_front_turn_body" - the line one above the delegate trace at
    agent.py:21180, which is where the ack for this turn actually comes from.
    Proximity was not enough either; the site is what identifies it.
    """
    lines = _trace_lines(app)
    delegate = [ln for ln in lines if '"fast_delegate"' in ln]
    assert delegate, "the turn did not take the fast-delegate path: " + \
        str([ln[:80] for ln in lines[-6:]])
    acked = [ln for ln in lines
             if '"reaction"' in ln and "work_started" in ln
             and '"_front_turn_body"' in ln]
    assert acked, (
        "no work_started reaction from _front_turn_body was traced: the "
        "delegate's ack is missing")
    assert app.tg.reacts, "the trace says acked and nothing was sent"


def test_a_turn_completes_on_a_store_that_predates_the_column(tmp_path):
    """The live failure end to end: the store his box has, and a front turn
    that delegates - the path that died in task_create with "table tasks has
    no column named depth" and surfaced to him as "Something broke on my
    side"."""
    from tests.test_core import make_app, run
    st = Store(str(tmp_path))
    try:
        st.db.executescript(TASKS_BEFORE_DEPTH)
        st.db.execute("DROP TABLE tasks")
        st.db.execute("ALTER TABLE tasks_old RENAME TO tasks")
        st.db.execute(f"PRAGMA user_version={M.CURRENT}")
        st.db.commit()
    finally:
        st.close()
    script = {"front": [{"tool_calls": [("delegate_task",
                                         {"title": "T", "brief": "b"})]},
                        {"content": "On it."}],
              "worker": [{"content": "Report: done."}]}
    app, srv = make_app(tmp_path, script)
    try:
        run(app.handle({"text": "make me a thing", "message_id": 1}))
        rows = app.store.tasks(10)
        said = [b for k, b in app.tg.sent if k == "text"]
    finally:
        # the front door decides this turn before the model: the scripted
        # front lane is never entered (scripts/script_inventory.py)
        assert turns_called(srv) == {}, turns_called(srv)
        srv.stop()
    assert rows, "no task row: the delegate path did not complete"
    got = app.store.task_get(rows[0]["id"])
    assert got["depth"] == 1, dict(got)
    # THE ACK IS THE REACTION, NOT A TEXT LINE (5bcaafa4, 12-09). This used to
    # assert `said` - a scripted "On it." from the model - and it passed until
    # the front learned to fast-delegate a clear work request in code:
    # agent.py:21103 says the reaction is the instant ack and a filler line on
    # top would be a second one. So the turn here never reaches the model, the
    # scripted reply is never consumed, and `said` is empty by design. Driven
    # by hand on a store at this shape the trace reads: turn_start -> delegate
    # -> task_origin id=1 -> reaction work_started -> fast_delegate ->
    # turn_end, tasks [1] with depth 1, tg.sent empty. He is not left
    # unanswered; the reaction is the answer. Do not put the "On it." back.
    _assert_the_fast_delegate_acked_him(app)


# ---------------------------------------------------------------------------
# THE REAL OLD STORE (12-16). The synthetic table above can pass while a real
# store differs in ways nobody wrote down - which is how tasks.depth got
# through in the first place. tests/fixtures/store-before-depth.db was written
# by the build at dea3f106^ (the commit before the depth column), by that
# build's own Store: schema version 3, tasks without depth, one message and
# one task row in it.

BEFORE_DEPTH = os.path.join(os.path.dirname(__file__), "fixtures",
                            "store-before-depth.db")


def _copy_old_store(tmp_path):
    import shutil
    shutil.copy(BEFORE_DEPTH, tmp_path / "solus.db")
    return tmp_path


def test_a_store_written_by_the_older_build_comes_up_whole(tmp_path):
    """Opened by this build: the version is already current, so nothing is
    pending, and tasks.depth still has to arrive."""
    data = _copy_old_store(tmp_path)
    store = Store(str(data))
    try:
        have = {r[1] for r in store.db.execute("PRAGMA table_info(tasks)")}
        assert "depth" in have, have
        # the set, not one name: main added tasks.parent_id and
        # task_notes.kind after this fixture was written, and the next column
        # will arrive the same way. What has to be true is that depth is among
        # what arrived, and that nothing the store needs is still missing.
        added = store.migration["columns_added"]
        assert "tasks.depth" in added, added
        assert store.db.execute(
            "SELECT 1 FROM pragma_table_info('tasks') WHERE name='depth'"
        ).fetchone(), added
        # the rows it came with are still there
        assert store.db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
        tid = store.task_create("new work", "a brief", None, 1)
        assert store.task_get(tid)["depth"] == 1
    finally:
        store.close()


def test_a_turn_completes_on_the_store_the_older_build_wrote(tmp_path):
    """The acceptance check, as a test: a front turn that delegates on the
    real old store, and the row it writes carries its depth."""
    from tests.test_core import make_app, run
    data = _copy_old_store(tmp_path)
    script = {"front": [{"tool_calls": [("delegate_task",
                                         {"title": "T", "brief": "b"})]},
                        {"content": "On it."}],
              "worker": [{"content": "Report: done."}]}
    app, srv = make_app(data, script)
    try:
        run(app.handle({"text": "make me a thing", "message_id": 1}))
        rows = app.store.tasks(10)
        said = [b for k, b in app.tg.sent if k == "text"]
    finally:
        # the front door decides this turn before the model: the scripted
        # front lane is never entered (scripts/script_inventory.py)
        assert turns_called(srv) == {}, turns_called(srv)
        srv.stop()
    assert rows, "no task row: the delegate path did not complete"
    assert app.store.task_get(rows[0]["id"])["depth"] == 1
    # the ack is the reaction, not a text line - see the longer note in
    # test_a_turn_completes_on_a_store_that_predates_the_column, and
    # agent.py:21103 for why (5bcaafa4, 12-09)
    _assert_the_fast_delegate_acked_him(app)


def test_the_doctor_says_the_version_and_what_the_last_start_added(tmp_path):
    from solus import doctor as _doctor
    from tests.test_core import make_app
    data = _copy_old_store(tmp_path)
    app, srv = make_app(data, [{"content": "ok"}])
    try:
        line = [c for c in _doctor.doctor(app)["checks"] if c["id"] == "schema"]
    finally:
        srv.stop()
    assert line, "the doctor has no schema line"
    assert f"schema version {M.CURRENT}" in line[0]["message"], line[0]
    # THE RULE IS THAT THE LINE NAMES WHAT WAS ADDED, NOT THE ONE COLUMN THAT
    # HAPPENED TO BE ADDED FIRST (12-16): this asserted "added tasks.depth",
    # which is the sentence's own wording with one column in it. The store this
    # fixture opens now adopts four columns, and the sentence is right to list
    # them all, so the assertion is on the fact - each column that was added is
    # named - rather than on the phrase and the order.
    # AND THE NAMES ARE COMPARED WHOLE (gate, 12-16): `"tasks.depth" in msg`
    # is a substring test, so a clause naming tasks.depth_extra in its place
    # satisfied it. The clause is split into names and each is compared as
    # one, which is the difference between proving a prefix and proving the
    # column.
    names = _added_clause(line[0]["message"])
    assert names is not None, line[0]
    for col in ("tasks.depth", "messages.msg_id"):
        assert col in names, (col, names)
    assert line[0]["level"] == "ok", line[0]


# ---- a migration on a connection that is already mid-transaction --------

class _Bare:
    """The smallest thing migrations.apply needs: execute, and the raw
    connection behind it, the same shape Store.db has."""

    def __init__(self, con):
        self._raw = con

    def execute(self, sql, *args):
        return self._raw.execute(sql, *args)


def test_an_upgrade_runs_when_the_connection_has_pending_work(tmp_path):
    """The store does not autocommit, so a write it made after the last
    commit leaves an implicit transaction open. The upgrade then could not
    take its own, and said "cannot start a transaction within a
    transaction" instead of moving the store forward."""
    data, path = _old_db(tmp_path)
    con = sqlite3.connect(path)
    try:
        con.execute("INSERT INTO messages(session, role, content, ts) "
                    "VALUES ('main', 'user', 'said after the last commit', "
                    "2.0)")
        assert con.in_transaction, "the write should leave a transaction open"
        db = _Bare(con)
        out = M.apply(db, path, data, SCHEMA)
        assert out["to"] == M.CURRENT, out
        assert M.version(db) == M.CURRENT
    finally:
        con.close()


def test_an_undo_runs_when_the_connection_has_pending_work(tmp_path):
    data, path = _old_db(tmp_path)
    store = Store(data)
    try:
        store.db.execute(
            "INSERT INTO memory(kind, text, ts) VALUES ('fact', 'pending', "
            "1.0)")
        assert store.db._raw.in_transaction, "boot should leave work open"
        res = M.downgrade(store.db, path, data)
        assert res["to"] == M.CURRENT - 1, res
        assert M.version(store.db) == M.CURRENT - 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# THE DOCTOR HAS TO SEE THE COLUMN, NOT ONLY THE VERSION (acceptance, 12-16).
# A copy of his live db taken without its -wal is a store that records the
# current version and is missing tasks.depth. The doctor printed "ok schema:
# The store is at schema version 3" and nothing else, because the additions it
# named lived in the memory of the process that did the adding.

def _added_clause(msg):
    """The names inside the clause that says they were added, or None. The
    gate measured what a bare "name in message" gives up: a sentence that
    only lists them (" Columns: messages.msg_id, tasks.depth") passed, so the
    test no longer proves the line claims they were added."""
    # the names carry dots of their own (tasks.depth), so the clause runs to
    # the end of the sentence that introduces it, not to the first period.
    # A LIST, not the sentence: `"tasks.depth" in "tasks.depth_extra"` is
    # true, so a substring test proves a prefix is there, not the column
    # (gate, 12-16). Each name is split out and compared whole.
    m = re.search(r"Columns added on an earlier start: (.+)$", msg or "")
    if not m:
        return None
    tail = m.group(1).split(" The stored tables are missing")[0]
    return [n.strip() for n in tail.rstrip(".").split(",") if n.strip()]


def _doctor_schema_line(app):
    from solus import doctor as _doctor
    line = [c for c in _doctor.doctor(app)["checks"] if c["id"] == "schema"]
    assert line, "the doctor has no schema line"
    return line[0]


def _probe_over(data):
    """`solus doctor` on a stopped instance: the read-only probe, which adds
    nothing, so what the store is missing stays missing."""
    from solus.doctor import _Probe
    from tests.test_core import make_cfg
    cfg = make_cfg(data, [])
    cfg.data_dir = str(data)          # the probe reads the dir it is given
    return _Probe(cfg)


def test_the_doctor_names_a_column_the_store_is_missing(tmp_path):
    """Acceptance's construction: a store that predates the column, opened
    read-only the way `solus doctor` opens a stopped instance - so nothing
    adds it - and the line has to name it."""
    data = _copy_old_store(tmp_path)
    probe = _probe_over(data)
    try:
        line = _doctor_schema_line(probe)
    finally:
        probe.store.close()
    assert "tasks.depth" in line["message"], line
    assert line["level"] == "warn", line


def test_a_healthy_store_names_no_missing_column(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    Store(str(data)).close()
    probe = _probe_over(data)
    try:
        line = _doctor_schema_line(probe)
    finally:
        probe.store.close()
    assert "missing" not in line["message"].lower(), line
    assert line["level"] == "ok", line


def test_a_column_adopted_by_an_earlier_start_is_still_named_today(tmp_path):
    """The other half: the additions are written where a later, read-only
    process can read them, so what happened to his store does not vanish with
    the process that did it."""
    data = _copy_old_store(tmp_path)
    Store(str(data)).close()          # a start that adopts tasks.depth
    probe = _probe_over(data)         # a later, read-only look
    try:
        line = _doctor_schema_line(probe)
    finally:
        probe.store.close()
    names = _added_clause(line["message"])
    assert names is not None, line
    assert "tasks.depth" in names, (names, line)


def test_a_column_a_migration_added_is_still_named_today(tmp_path):
    """The other adoption path: on a store old enough for the baseline to run,
    the columns arrive inside migrations.apply, not at open - so the record has
    to be written from what the migration reported, or the doctor can never say
    what that start did."""
    data, _path = _old_db(tmp_path)          # version 0: the baseline will run
    Store(data).close()
    probe = _probe_over(data)
    try:
        line = _doctor_schema_line(probe)
    finally:
        probe.store.close()
    names = _added_clause(line["message"])
    assert names is not None, line
    assert "tasks.depth" in names, (names, line)
