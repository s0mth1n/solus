"""doctor names a stale search index, and --fix rebuilds it (row 99, #84).

Every index in this store is derived: memory_fts from memory, document_fts
from document_chunks, vault_fts from memory, messages and the vault pages.
A derived index can drift - a crash between the row and the index, a copy of
the database taken mid-write, a hand-repaired table - and a drifted index
does not lose a row, it answers with one that used to be true or with nothing
at all, which reads as "he never said that".

The store repairs this on the next boot. `solus doctor --fix` did not, and
the report did not name it, so a box that is never restarted - or an operator
reading the report right now - was told everything was fine while search was
answering from a stale index. These tests plant the drift for real and hold
both halves:

  * the check names the index that drifted, and
  * the repair rebuilds it, after which the row is findable again and the
    entry that led nowhere is gone,

and the dry run lists the rebuild without touching the index, because a plan
that repairs is not a plan.
"""
import os
import sqlite3
import time

from tests.test_fixes import make_app
from solus import doctor
from solus import store as _store

FACT = "the spare key hangs by the red door"
GHOST = "ghost entry that no message row holds"


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    return app, srv


def _consistent(app):
    """A store whose indexes agree with its rows: one memory row, indexed."""
    db = app.store.db
    db.execute("INSERT INTO memory(kind, text, ts) VALUES ('fact', ?, ?)",
               (FACT, time.time()))
    db.commit()
    app.store.rebuild_memory_fts()
    app.store.rebuild_vault_fts()
    assert app.store.memory_fts_intact() is True
    assert app.store.vault_fts_intact() is True


def _drift(app):
    """An index entry with no row behind it: a search returns a hit that
    leads nowhere, and the count no longer matches the table it indexes."""
    db = app.store.db
    db.execute("INSERT INTO vault_fts(source, ref, text) "
               "VALUES ('message', '999999', ?)", (GHOST,))
    db.commit()
    assert app.store.vault_fts_intact() is False


def _fts_line(report):
    return [c for c in report["checks"] if c["id"] == "fts"]


def test_the_report_names_the_index_that_drifted(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _consistent(app)
        _drift(app)
        lines = _fts_line(doctor.doctor(app))
        assert len(lines) == 1, lines
        assert lines[0]["level"] == "warn", lines
        assert "vault" in lines[0]["message"], lines
        # and it says the thing that makes the repair safe to run
        assert "rebuilt from its rows" in lines[0]["message"], lines
        assert "solus doctor --fix" in lines[0]["fix"], lines
    finally:
        srv.stop()


def test_a_healthy_index_gets_no_line_at_all(tmp_path):
    """The check is an INSERT, so a connection that cannot write reports every
    index broken; this is the test that would have caught that."""
    app, srv = _app(tmp_path)
    try:
        _consistent(app)
        assert _fts_line(doctor.doctor(app)) == []
    finally:
        srv.stop()


def test_the_dry_run_lists_the_rebuild_and_rebuilds_nothing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _consistent(app)
        _drift(app)
        got = {r["id"]: r for r in doctor.repair(app, dry_run=True)}
        assert "fts" in got, got
        assert got["fts"]["ok"] is True, got
        assert got["fts"]["action"].startswith("would rebuild"), got["fts"]
        assert "vault" in got["fts"]["action"], got["fts"]
        # nothing moved: the drift is still there
        assert app.store.vault_fts_intact() is False
    finally:
        srv.stop()


def test_the_repair_rebuilds_it_and_the_row_is_findable_again(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _consistent(app)
        _drift(app)
        # the ghost entry is what a search hits while the index is drifted
        assert app.store.vault_fts_search("ghost"), \
            "the planted drift is not visible to a search"

        got = {r["id"]: r for r in doctor.repair(app)}
        assert got.get("fts", {}).get("ok"), got
        assert "rebuilt" in got["fts"]["action"], got["fts"]

        assert app.store.vault_fts_intact() is True
        assert app.store.memory_fts_intact() is True
        # the row that is really there is still findable, and the ghost is not
        found = app.store.vault_fts_search("spare key red door")
        assert any(FACT in (h.get("text") or "") for h in found), found
        assert not app.store.vault_fts_search("ghost"), "the ghost survived"
    finally:
        srv.stop()


def test_the_repair_works_on_a_stopped_box_with_no_app(tmp_path):
    """`solus doctor --fix` runs with no agent: the repair opens its own
    connection, so it must not depend on a live app object."""
    app, srv = _app(tmp_path)
    try:
        _consistent(app)
        _drift(app)
        data_dir = app.cfg.data_dir
    finally:
        srv.stop()
    assert "vault" in doctor._stale_indexes(data_dir)
    doctor._rebuild_indexes(data_dir, ["vault"])
    assert doctor._stale_indexes(data_dir) == []
    con = sqlite3.connect(os.path.join(data_dir, "solus.db"))
    try:
        con.row_factory = sqlite3.Row
        assert _store.indexes_intact(con)["vault"] is True
    finally:
        con.close()


def test_a_blank_row_does_not_make_a_rebuilt_index_read_as_broken(tmp_path):
    """A REPAIR THAT DOES NOT CONVERGE IS NOT A REPAIR (12-19).

    The rebuild indexed every row, blank ones included, while the check counts
    only rows that have text - so one whitespace-only message made a
    successful rebuild report the vault index broken, and `solus doctor --fix`
    listed the same index again on the next run. A blank memory row was worse:
    the rebuild fixed memory and then reported vault broken, which it had not
    been before.
    """
    app, srv = _app(tmp_path)
    try:
        _consistent(app)
        db = app.store.db
        db.execute("INSERT INTO memory(kind, text, ts) VALUES ('fact', ?, ?)",
                   ("   ", time.time()))
        db.execute("INSERT INTO messages(session, role, content, ts) "
                   "VALUES ('chat', 'user', ?, ?)", ("  \n ", time.time()))
        db.commit()
        # a blank memory row IS drift for the memory index (external content:
        # every row needs its entry), so the repair has to fix it
        assert app.store.memory_fts_intact() is False
        app.store.rebuild_memory_fts()
        assert app.store.memory_fts_intact() is True
        # and the vault index must not be reported broken by that same blank
        # row after the rebuild, which is what did not converge before
        app.store.rebuild_vault_fts()
        assert app.store.vault_fts_intact() is True
        # the doctor agrees: no fts line at all after the repair
        assert _fts_line(doctor.doctor(app)) == []
        # and a second repair changes nothing, which is what converging means
        app.store.rebuild_vault_fts()
        assert app.store.vault_fts_intact() is True
    finally:
        srv.stop()
