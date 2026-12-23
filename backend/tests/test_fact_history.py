"""What a fact says now, and what it used to say.

The store has kept every retired row with superseded_by and valid_to all
along, and since 12-16 the audit names the rule that retired it. None of it
reached him: recall returns live rows only, so a correction was invisible
unless he remembered saying the first thing.
"""
import os

from stick.tools import run_tool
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


def test_the_rule_comes_from_the_real_correction_path(tmp_path):
    """The day path writes the audit row itself (12-16, in main), so this
    drives the real correction and reads the rule the app wrote. Writing the
    audit row here instead would pin a case production already satisfies and
    would not notice if the real path stopped writing it."""
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday"])
    out = _history(app, "shoot")
    wrote = [r["action"] for r in app.store.db.execute(
        "SELECT action FROM audit ORDER BY id")]
    srv.stop()
    assert "day_fact_replaced_same" in out, out
    assert "day_fact_replaced_same" in wrote, wrote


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


def test_a_topic_with_no_words_that_name_it_matches_nothing(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday"])
    out = _history(app, "a b")
    srv.stop()
    assert out.startswith("Nothing stored matches"), out


def test_no_topic_lists_what_changed_lately(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday"])
    out = run(run_tool("fact_history", {}, _ctx(app), app))
    srv.stop()
    assert "1 change in the last 24 hours" in out, out
    assert 'now "the shoot is on Saturday' in out, out
    assert 'was "the shoot is on Friday' in out, out
    assert "day_fact_replaced_same" in out, out


def test_nothing_changed_says_so(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday"])
    out = run(run_tool("fact_history", {}, _ctx(app), app))
    srv.stop()
    assert out.startswith("Nothing has changed in the last 24 hours"), out


def test_the_change_list_caps_and_says_how_many_there_were(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, ["the shoot is on friday", "actually the shoot is on saturday",
                "no, the shoot is on sunday", "wait, the shoot is on monday"])
    out = run(run_tool("fact_history", {"limit": 1}, _ctx(app), app))
    srv.stop()
    assert out.startswith("3 changes in the last 24 hours"), out
    # limit is the number of rows he sees, so one row is one row
    assert "showing 1" in out, out
    assert out.count("  now ") == 1, out


def test_a_front_turn_can_read_the_chain(tmp_path):
    """The gate must not be what stops the front answering "what did I say
    before about the shoot".

    fact_history was in FRONT_ADMIN from 12-17 to 12-18 as a byte move (596
    bytes off the front schema), not because reading a fact's history is an
    administrative act: a worker may call it, and once it was off FRONT_TOOLS
    the block saved nothing - the refusal it produced promised a use_toolsets
    hop that could not put it back in a schema it was never in. It is on the
    front schema now, and the line it costs is argued in
    tests/test_prompt_registry.py.
    """
    from stick import tools
    app, srv = _app(tmp_path)
    c = _ctx(app)
    c.front_admin_gate = True                    # a real front turn (12-18)
    c.enabled_toolsets = tools.front_default_toolsets()
    try:
        assert tools.tool_offered("fact_history", c) is True
        offered = {t["function"]["name"]
                   for t in tools.filter_tools(tools.FRONT_TOOLS, c)}
        assert "fact_history" in offered, (
            "the front can call it by name but will never think of a tool it "
            "is not shown; that was the state this fixes")
        assert tools.tool_offered("memory_file", c) is False
    finally:
        srv.stop()
