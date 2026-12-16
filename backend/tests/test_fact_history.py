"""What a fact says now, and what it used to say.

The store has kept every retired row with superseded_by and valid_to all
along, and since 12-16 the audit names the rule that retired it. None of it
reached him: recall returns live rows only, so a correction was invisible
unless he remembered saying the first thing.
"""
import os

from solus.tools import run_tool
from test_core import make_app, run


def _app(tmp_path):
    return make_app(str(tmp_path), {"front": [{"content": "ok"}] * 12,
                                    "memory": [{"content": "NOTHING"}] * 8,
                                    "quick": [{"content": "ok"}] * 6})


def _ctx(app):
    return type("C", (), {
        "data_path": lambda self, p: os.path.join(app.cfg.data_dir, p),
        "files": [], "task_id": 1, "store": app.store, "cfg": app.cfg,
        "trace": lambda *a, **k: None, "bump": lambda *a, **k: None})()


def _send(app, texts):
    import asyncio

    async def go():
        for i, t in enumerate(texts, 1):
            await app.handle({"text": t, "message_id": i, "chat_id": 555})
            await asyncio.sleep(0.3)
    run(go())


def _history(app, topic):
    return run(run_tool("fact_history", {"topic": topic}, _ctx(app), app))


def test_the_chain_shows_the_live_row_and_what_it_replaced(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday"])
    out = _history(app, "shoot")
    srv.stop()
    assert "the shoot is on Saturday" in out, out
    assert "now." in out, out
    assert "before that" in out and "the shoot is on Friday" in out, out


def test_the_rule_is_shown_when_the_audit_has_one(tmp_path):
    """The day path writes this audit row (12-16). On a tree without that
    branch the store holds the chain but not the reason, so the row is
    written here: the test is that the reason is rendered when it exists,
    not that some other branch produced it."""
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday"])
    old_id = app.store.db.execute(
        "SELECT id, superseded_by FROM memory WHERE superseded_by IS NOT NULL"
    ).fetchone()
    assert old_id, "nothing was retired, so there is no chain to explain"
    app.store.audit_add("model", "day_fact_replaced_same",
                        "old=%d new=%d" % (old_id["id"],
                                           old_id["superseded_by"]))
    out = _history(app, "shoot")
    srv.stop()
    assert "day_fact_replaced_same" in out, out


def test_two_corrections_show_as_a_chain_newest_first(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday",
                "no, the shoot is on sunday"])
    out = _history(app, "shoot")
    srv.stop()
    lines = [ln for ln in out.splitlines() if ln.strip()]
    assert "Sunday" in lines[0], lines
    assert "Saturday" in lines[1], lines
    assert "Friday" in lines[2], lines


def test_a_fact_never_corrected_has_no_history_line(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday"])
    out = _history(app, "shoot")
    srv.stop()
    assert "the shoot is on Friday" in out, out
    assert "before that" not in out, out


def test_an_unknown_topic_says_so_rather_than_returning_nothing(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday"])
    out = _history(app, "submarine")
    srv.stop()
    assert out.startswith("Nothing stored matches"), out


def test_a_topic_needs_words_that_name_it(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday"])
    out = _history(app, "  ")
    srv.stop()
    assert out.startswith("error:"), out
