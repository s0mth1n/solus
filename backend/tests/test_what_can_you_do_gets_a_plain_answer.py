"""VISION.md: "What can you do?" gets a plain answer.

In a few lines of what to ask for, not a list of commands. Nothing answered it:
a grep of backend/solus/ for "what can you do" found nothing, and the only
answer that existed was /help, which lists commands - the one thing VISION.md
rules out. It is read in _plain_command_inner, before any model call, the way
the clock question and the instructions question are.

The second test is the control that matters: the matcher is a whole-message
match, so "what can you do about the leak in the roof" is still a question
about the roof. A prefix match would have swallowed it and answered a question
he did not ask.
"""
from test_core import make_app, run


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _ask(tmp_path, text, message_id=11):
    app, srv = make_app(tmp_path, [])
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))
    try:
        run(app.handle({"text": text, "message_id": message_id}))
        return _texts(app), seen
    finally:
        srv.stop()


def test_what_can_you_do_gets_a_plain_answer(tmp_path):
    texts, seen = _ask(tmp_path, "what can you do?")
    assert texts, "no answer at all"
    line = texts[-1]
    assert "can_do_plain" in seen, seen[-6:]
    # a few lines of what to ask for, naming work the product does
    for word in ("reminder", "book", "look something up", "message"):
        assert word in line.lower(), (word, line)
    # and not a menu of commands to learn
    assert "/" not in line, line
    assert line.count("\n") <= 4, line


def test_a_question_about_something_is_not_the_canned_answer(tmp_path):
    """The matcher is whole-message: an ask about a leak is about the leak."""
    texts, seen = _ask(tmp_path, "what can you do about the leak in the roof", 12)
    assert "can_do_plain" not in seen, seen[-6:]
    assert not any("Anything you would ask a person to do" in t for t in texts), \
        texts
