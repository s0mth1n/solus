"""The fold puts his actual messages in front of the summariser.

Row 2 of the comparison (in-turn context fitting), ported 12-17 from Hermes
agent/context_compressor.py::_build_verbatim_user_section (read at
NousResearch/hermes-agent HEAD).

THE HOLE THIS CLOSES, measured shape rather than theory: the fold builds its
prompt from `f"{role}: {content[:300]}"` lines, so a message longer than 300
characters reaches the summariser already cut - and a preference with its
condition at the end ("only book it if it is under 4000") arrives as the
preference with no condition. The summariser then cannot keep what it never
saw, and the summary says "book the flight". A better prompt does not fix a
missing input, so the words go in, word for word, newest first.
"""

ASK_TAIL = "and only book it if it is under 4000 rupees, not a paisa more"
LONG_ASK = ("Look at the flights to Delhi for the 3rd, the morning ones, "
            "nothing after noon because I have the standup, and I would "
            "rather pay a little more for a seat I can pick, " + ASK_TAIL)


def _app(tmp_path, replies):
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, replies)
    app.cfg.history_messages = 2
    app.cfg.summary_cap = 900
    return app, srv


def _fill(app, ask=LONG_ASK):
    app.store.add_message("chat", "user", ask)
    for i in range(40):
        app.store.add_message("chat", "user" if i % 2 == 0 else "assistant",
                              f"filler {i} about the weather")
    app.store.add_message("chat", "user", "and the pickup time?")
    app.store.add_message("chat", "assistant", "Noted.")


def _prompts(srv):
    import json
    return "\n".join(json.dumps(r) for r in srv.requests)


def test_the_summariser_is_given_his_words_uncut(tmp_path):
    """The end-to-end shape: the request the fold makes carries the tail of a
    message the 300-character line cut would have removed."""
    from tests.test_core import run
    app, srv = _app(tmp_path, [{"content": "He is looking at flights."}])
    try:
        _fill(app)
        assert run(app._roll_summary()) is True
        sent = _prompts(srv)
        assert ASK_TAIL in sent, sent[-1500:]
        assert "His own words (verbatim, newest first)" in sent, sent[-1500:]
        assert "override any paraphrase" in sent, sent[-1500:]
    finally:
        srv.stop()


def test_the_section_is_newest_first_and_says_it_overrides_the_summary():
    from solus import summ
    rows = [{"role": "user", "content": "the older ask"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "the newer ask"}]
    out = summ.verbatim_user_section(rows)
    assert out.index("the newer ask") < out.index("the older ask"), out
    assert "override any paraphrase" in out, out
    assert "ok" not in out, "an assistant line is not his words"


def test_the_apps_own_rows_are_not_quoted_as_his(tmp_path):
    """A batch label and an injected context marker are rows with role
    "user"; quoting them would put the app's voice in his mouth."""
    from solus import summ
    rows = [{"role": "user", "content": "[3 messages, handle each]\nbook it"},
            {"role": "user", "content": "[System: context restored]"},
            {"role": "user", "content": "   "},
            {"role": "user", "content": "the real one"}]
    out = summ.verbatim_user_section(rows)
    assert "the real one" in out, out
    assert "handle each" not in out, out
    assert "context restored" not in out, out


def test_the_budget_keeps_the_newest_and_says_what_it_cut():
    from solus import summ
    rows = [{"role": "user", "content": "old " + ("x" * 400)},
            {"role": "user", "content": "new " + ("y" * 400)}]
    out = summ.verbatim_user_section(rows, budget=200, one=200)
    assert "new yyy" in out, out
    assert "old xxx" not in out, "the budget has to spend on the newest first"
    assert "cut " in out and "the message is longer" in out, out


def test_a_region_with_no_real_user_message_adds_nothing():
    from solus import summ
    assert summ.verbatim_user_section([]) == ""
    assert summ.verbatim_user_section(
        [{"role": "assistant", "content": "hello"}]) == ""
    assert summ.verbatim_user_section(
        [{"role": "user", "content": "[2 messages, one thought]\nhi"}]) == ""
