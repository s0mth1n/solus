"""The fold's prompt keeps his uncertainty, and nothing downstream eats it.

Measured before this file existed: a fold turned "i think mom's flight might
be friday, not sure yet" into "Mom's flight is Friday 6pm". The prompt asked
for numbers and dates verbatim and said "do not guess"; it said nothing
about a hedge, a negation or a condition, and there was no place in the
summary to put doubt. compact.py's PROMPT already had that place - an
"UNVERIFIED: <claim> - <basis>" line - and the fold did not use it.

The model output in these tests is scripted, so the model's tendency is
unmeasured. What is pinned is the contract the prompt states and that the
pipeline preserves a summary that follows it.
"""
import asyncio


def test_the_fold_asks_for_uncertainty_in_the_same_shape_as_compaction():
    from solus import compact, summ
    for p in (summ.PROMPT, compact.PROMPT):
        assert "UNVERIFIED: <claim> - <basis>" in p, p[:200]
    for word in ("might", "maybe", "I think", "not sure"):
        assert word in summ.PROMPT, word
    assert "negation" in summ.PROMPT.lower()
    assert "condition" in summ.PROMPT.lower()


def _app(tmp_path, reply):
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, [{"content": reply}])
    app.cfg.history_messages = 2
    return app, srv


def _fill(app):
    for i in range(40):
        app.store.add_message("chat", "user" if i % 2 == 0 else "assistant",
                              f"filler {i} about the weather")
    app.store.add_message("chat", "user",
                          "i think mom's flight might be friday, not sure yet")
    app.store.add_message("chat", "assistant", "Kept as a maybe.")
    app.store.add_message("chat", "user", "don't book the 6am one")
    app.store.add_message("chat", "assistant", "Understood.")


HEDGED = ("He thinks mom's flight might be Friday and is not sure yet. He "
          "said not to book the 6am one.\n"
          "UNVERIFIED: the flight date - he only said he thinks it is Friday")


def test_a_summary_that_keeps_the_hedge_survives_the_fold(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path, HEDGED)
    try:
        _fill(app)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert "might be Friday" in text, "the hedge was normalised away"
        assert "not sure" in text
        assert "UNVERIFIED: the flight date" in text, \
            "the unverified line the prompt asks for was stripped"
    finally:
        srv.stop()


def test_the_unverified_line_is_not_read_as_a_plan(tmp_path):
    """strip_plans removes invented to-dos; it must not take the doubt line
    with them."""
    from solus import summ
    text = ("He might fly Friday.\n"
            "UNVERIFIED: the day - he only said he thinks so\n"
            "Next steps: book it")
    out = summ.strip_plans(text)
    assert "UNVERIFIED: the day" in out
    assert "Next steps" not in out


def test_the_doubt_line_has_one_spelling(tmp_path):
    """The prompt names it "Unverified:" and gives the shape as
    "UNVERIFIED:", so a model can follow either. Both end up stored the same
    way, or the fold and compaction write the same line in two cases and
    neither recognises the other's."""
    from solus import summ
    for given in ("Unverified: the day - he only said he thinks so",
                  "## Unverified: the day - he only said he thinks so",
                  "UNVERIFIED: the day - he only said he thinks so",
                  "unverified - the day, he only thinks so"):
        out = summ.normalise_unverified(given)
        assert out.startswith("UNVERIFIED: "), (given, out)

    from tests.test_core import run
    app, srv = _app(tmp_path, "He might fly Friday.\n"
                              "Unverified: the day - he only thinks so")
    try:
        _fill(app)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert "UNVERIFIED: the day" in text, text
        assert "Unverified:" not in text
    finally:
        srv.stop()
