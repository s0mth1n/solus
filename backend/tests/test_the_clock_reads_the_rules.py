"""The clock line reads the rules table, and only the rules table.

A rule he set was stored in constraints(), confirmed with "Noted as a rule, not
a job", and then ignored by the next clock line, because _time_rule read the
memory table (main 12-17). Reading both fixed that and broke something quieter:
a revoked rule stays in memory as an old row, so appending memory to constraints
lets a stale row put a revoked rule back in force. One fact, one home.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

from test_core import make_app  # noqa: E402

RULE = ("from now on always give me times in 12-hour format with am and pm")


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    return app, srv


def test_the_clock_line_reads_the_rule_he_just_set(tmp_path):
    app, srv = _app(tmp_path)
    try:
        assert app._time_rule()["hour24"] is True, "no rule yet: 24-hour"
        app.store.constraint_add(RULE)
        assert app._time_rule()["hour24"] is False, (
            "the rule he was told was noted is not in force")
        out = app._clock_hm(time.time())
        assert out.endswith(("AM", "PM")), out
    finally:
        srv.stop()


def test_revoking_the_rule_puts_the_clock_line_back(tmp_path):
    app, srv = _app(tmp_path)
    try:
        got = app.store.constraint_add(RULE)
        cid = got["id"] if isinstance(got, dict) else int(got)
        assert app._time_rule()["hour24"] is False
        assert app.store.constraint_remove(cid) is True
        assert app._time_rule()["hour24"] is True, (
            "the rule is revoked and the clock still reads it")
        out = app._clock_hm(time.time())
        assert not out.endswith(("AM", "PM")), out
    finally:
        srv.stop()


def test_a_memory_row_cannot_resurrect_a_revoked_rule(tmp_path):
    """The reason the reader takes one source. The old row is still in memory
    after a revocation - that is how the table works - so a reader that reads
    both would put the rule back in force with nothing to show for it."""
    app, srv = _app(tmp_path)
    try:
        got = app.store.constraint_add(RULE)
        cid = got["id"] if isinstance(got, dict) else int(got)
        app.store.db.execute(
            "INSERT INTO memory(kind, text, ts) VALUES ('preference', ?, ?)",
            (RULE, time.time()))
        app.store.db.commit()
        rows = app.store.db.execute(
            "SELECT count(*) FROM memory WHERE text=?", (RULE,)).fetchone()[0]
        assert rows >= 1, "the stale memory row was not written"
        assert app.store.constraint_remove(cid) is True
        assert app._time_rule()["hour24"] is True, (
            "a memory row resurrected a revoked rule")
    finally:
        srv.stop()
