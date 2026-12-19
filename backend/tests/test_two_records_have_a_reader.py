"""Two records were written and never read; now the doctor shows both.

Issue #192. `walimport` wrote `memory_import_last` after an import and nothing
read it. `agent` wrote `rows_answer_dropped:last` beside its `:n` sibling, and
`:n` was only read to be incremented, so neither the count nor the dropped
text was ever shown to anyone. docs/REGRESSIONS.md:341 describes the pair as
holding "the count, the dropped text and the time", which was true of the
store and false of the product.

The fix keeps both writes - each records something that happened - and gives
them the reader they were written for: `doctor.records`, which `doctor.status`
carries, so the doctor and /status show them. These tests set the records and
read them back through `status`, and the canfail entry "the doctor stops
reading the two records" reds them when the reader is removed.
"""
import json

from solus import doctor
from test_core import make_app


def test_the_last_dropped_rows_answer_is_shown(tmp_path):
    """The count and the last drop (its size, the dropped text and the time)
    reach the status a person reads."""
    app, srv = make_app(tmp_path, [])
    try:
        app.store.kv_set("rows_answer_dropped:n", "3")
        app.store.kv_set("rows_answer_dropped:last", json.dumps(
            {"n": 2, "head": ["your flight lands at 6pm",
                              "the gate is B12"],
             "at": "2026-12-19T09:00:00"}))
        got = doctor.status(app)["records"]["rows_answer_dropped"]
    finally:
        srv.stop()
    assert got["count"] == 3, got
    assert got["last"]["n"] == 2, got
    assert got["last"]["head"][0] == "your flight lands at 6pm", got
    assert got["last"]["at"] == "2026-12-19T09:00:00", got


def test_the_last_memory_import_is_shown(tmp_path):
    """What the last WAL import found - file, sizes, counts, when - is the
    question `memory_import_last` was written to answer."""
    app, srv = make_app(tmp_path, [])
    try:
        app.store.kv_set("memory_import_last", json.dumps(
            {"file": "wal-20261218", "bytes": 4096, "rows_in_wal": 12,
             "missing": 1, "imported": 9, "skipped": 2,
             "at": 1797650000.0}, sort_keys=True))
        got = doctor.status(app)["records"]["memory_import_last"]
    finally:
        srv.stop()
    assert got["file"] == "wal-20261218", got
    assert got["imported"] == 9 and got["skipped"] == 2, got


def test_no_record_and_a_broken_record_read_as_nothing(tmp_path):
    """A status never raises and never invents: absent is None, junk is None,
    and the count is 0 rather than an error."""
    app, srv = make_app(tmp_path, [])
    try:
        empty = doctor.status(app)["records"]
        assert empty["rows_answer_dropped"] == {"count": 0, "last": None}
        assert empty["memory_import_last"] is None
        app.store.kv_set("rows_answer_dropped:n", "not a number")
        app.store.kv_set("rows_answer_dropped:last", "{not json")
        app.store.kv_set("memory_import_last", "[1, 2, 3]")
        broken = doctor.status(app)["records"]
    finally:
        srv.stop()
    assert broken["rows_answer_dropped"] == {"count": 0, "last": None}
    assert broken["memory_import_last"] is None
