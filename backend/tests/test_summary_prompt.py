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
    from stick import compact, summ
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
    from stick import summ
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
    from stick import summ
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


def _system_seen(app, text):
    """The system prompt the front turn actually builds, captured at _chat:
    no model call, so this pins the prompt and nothing else."""
    seen = {}

    async def capture(msgs, **kw):
        if "system" not in seen:
            seen["system"] = " ".join(str(m.get("content") or "")
                                      for m in msgs
                                      if m.get("role") == "system")
        return {"role": "assistant", "content": "Sure.", "tool_calls": []}
    app._chat = capture
    from tests.test_core import run
    run(app._handle_inner({"text": text, "message_id": 31, "chat_id": 5,
                           "from_id": 7}))
    return seen.get("system", "")


def test_the_front_prompt_says_what_unverified_means(tmp_path):
    """The marker is the thing telling the reader not to assert the claim. A
    marker the reader ignores is worse than no marker."""
    app, srv = _app(tmp_path, {"front": [{"content": "Sure."}] * 4,
                               "memory": [{"content": "NOTHING"}] * 4,
                               "quick": [{"content": "ok"}] * 4})
    try:
        app.store.chat_summary_set(
            "He might fly on Friday.\n"
            "UNVERIFIED: the flight day - he only said he thinks so", 1, "chat")
        system = _system_seen(app, "when do I fly?")
        assert "UNVERIFIED: the flight day" in system, \
            "the summary never reached the prompt"
        assert "answer it as uncertain" in system, \
            "the front prompt does not say what UNVERIFIED means"
        assert "never state it as fact" in system
    finally:
        srv.stop()


def test_a_summary_without_the_marker_adds_no_instruction(tmp_path):
    app, srv = _app(tmp_path, {"front": [{"content": "Sure."}] * 4,
                               "memory": [{"content": "NOTHING"}] * 4,
                               "quick": [{"content": "ok"}] * 4})
    try:
        app.store.chat_summary_set("He likes tea.", 1, "chat")
        system = _system_seen(app, "hello")
        assert "He likes tea." in system
        assert "answer it as uncertain" not in system
    finally:
        srv.stop()


def test_the_warning_catches_an_invented_name_or_number():
    from stick import summ
    msgs = ["i think mom's flight might be friday, not sure yet",
            "don't book the 6am one", "book it only if it's under 4000",
            "the booking ref is QX7741"]
    assert "saturday" in summ.invented_names(
        "Mom's flight is Saturday 6pm.", msgs)
    assert "5000" in summ.invented_names(
        "The price limit is 5000 rupees.", msgs)
    assert summ.invented_names("Mom's flight is Friday 6pm.", msgs) == []
    assert summ.invented_names(
        "He thinks mom's flight might be Friday.\n"
        "UNVERIFIED: the day - he only thinks so", msgs) == []


def test_the_warning_cannot_see_a_hedge_collapsed_into_a_fact():
    """Stated as a test because it is the boundary of the check, not a gap
    somebody will find later: a hedge, a negation and a condition are all
    made of words the messages already contain."""
    from stick import summ
    msgs = ["i think mom's flight might be friday, not sure yet",
            "don't book the 6am one", "book it only if it's under 4000"]
    assert summ.invented_names("Mom's flight is Friday 6pm.", msgs) == []
    assert summ.invented_names("He wants the 6am flight booked.", msgs) == []
    assert summ.invented_names("The price limit is 4000 rupees.", msgs) == []
