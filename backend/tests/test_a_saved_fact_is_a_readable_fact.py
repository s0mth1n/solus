"""What remember writes is what recall reads (#294, 12-21).

On the A34 the remember tool answered "saved" for `remember that my spare
phone is the A34`, and 33 minutes later, against the same store, `recall
{"query": "spare phone"}` said "nothing remembered about that" - twice. The
fact was there: a daily_notes row, vault/timeline/2026-12.md, log.jsonl. What
was missing was the entry in the derived search index, and every write to
that index is traced rather than raised, so the save was reported as a save.

Two ends, one loop:

- the read end: vault_fts is an accelerator, not the record. When it finds
  nothing, recall asks the memory table itself, so a live row is never
  invisible because an index write failed.
- the write end: "saved" is said only for a row that is in the store and
  live, or a fact the read path can actually find. A save that did not land
  is not softened into "stored somewhere recall cannot see" - it is not
  saved, and the tool says so.

The strings are the phone's own, from the issue's tool_call lines.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402

from stick import agent as ag  # noqa: E402
from stick import tools  # noqa: E402

SAID = "remember that my spare phone is the A34"
ARGS = {"kind": "fact", "text": "my spare phone is the A34"}
ASK = {"query": "spare phone"}


def _ctx(app):
    ctx = tools.ToolContext(None, app.store)
    ctx.app = app
    return ctx


def _remember(app, args=None):
    """The tool call the phone made, in the turn it made it in."""
    ctx = _ctx(app)
    tok = ag._TURN_TEXT.set(SAID)
    try:
        return tools._remember(dict(args or ARGS), ctx, app), ctx
    finally:
        ag._TURN_TEXT.reset(tok)


def _recall(app, ask=None):
    return tools._recall(dict(ask or ASK), _ctx(app), app)


def test_the_phone_sentence_is_remembered_and_recalled(tmp_path):
    """The loop the issue asks for, in the issue's own words: the sentence
    saves, and the query that could not find it finds it."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    said, _ = _remember(app)
    assert said == "saved", said
    got = _recall(app)
    assert "A34" in got, got
    assert "nothing remembered" not in got, got
    srv.stop()


def test_a_fact_whose_index_write_failed_is_still_recalled(tmp_path):
    """The phone's state: the row landed, the index entry did not.

    A derived-index write that fails is traced, not raised - the row is
    committed and "saved" is true, and before this the query that should
    find it answered "nothing remembered about that". The index is the
    accelerator; the table is the record.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    def _no_index(*a, **k):
        raise RuntimeError("vault_fts write failed")
    app.store.vault_fts_add = _no_index
    said, _ = _remember(app)
    assert said == "saved", said
    rows = [dict(r) for r in app.store.db.execute(
        "SELECT id, text, superseded_by FROM memory").fetchall()]
    assert rows and rows[0]["superseded_by"] is None, rows
    got = _recall(app)
    assert "A34" in got, got
    srv.stop()


def test_a_save_that_did_not_land_does_not_say_saved(tmp_path):
    """The other end: a write the store refused is not reported as saved.

    This is the one message the issue rules out - a success for a fact that
    cannot be read back.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    app.store.remember = lambda *a, **k: None
    said, _ = _remember(app)
    assert said != "saved", said
    assert said.startswith("not saved"), said
    assert "A34" not in _recall(app), "a refused save came back as remembered"
    srv.stop()


def test_a_repeat_save_still_says_saved(tmp_path):
    """A fact the store already holds is saved, not a failure: the store
    answers None for a duplicate too, and the read path is what tells the
    two apart."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    assert _remember(app)[0] == "saved"
    assert _remember(app)[0] == "saved"
    rows = app.store.db.execute(
        "SELECT count(*) c FROM memory WHERE superseded_by IS NULL"
    ).fetchone()["c"]
    assert rows == 1, rows
    srv.stop()
