"""A question to him carries a pick (12-19, backlog block 2).

THE ASK. "Asks only for his decisions, and brings a pick." Every place Stick
composes a question that asks him to choose - which task to park, which file he
meant, which of the artefacts he is answering about - used to hand him the
options and nothing else, so the judgement came straight back to him.

WHAT IT DOES NOW. Each of those questions ends with one line naming the option
the look itself points at, and why: the newest match, the only one there, or
the task that has been running longest. The pick is always one of the options
the same sentence names, so it cannot be about something he was not shown, and
the question still waits for his answer - nothing is chosen for him.

WHAT IS DELIBERATELY UNCHANGED: a question with nothing to choose between (a
look that found nothing) carries no pick, because inventing one there would be
a guess about a file that may not exist. The delete still waits for a yes on a
file that was named back to him.
"""
import asyncio

from stick.agent import _referent_which_line, _which_one_line, _with_a_pick

from test_core import make_app, run


def test_the_helper_keeps_the_question_and_adds_one_line():
    out = _with_a_pick("Which one: the red one or the blue one?",
                       "the blue one", "the newest match")
    assert out.startswith("Which one: the red one or the blue one?"), out
    assert out.endswith("I'd go with the blue one - the newest match."), out
    assert out.count("I'd go with") == 1, out


def test_no_pick_leaves_the_question_exactly_as_it_was():
    """A look that found nothing has nothing to recommend, and a made-up pick
    would point at a file that may not exist."""
    assert _with_a_pick("Which one? I have nothing here.", "") == \
        "Which one? I have nothing here."


def test_a_which_one_question_carries_the_newest_pick():
    cands = [{"title": "leak-report.pdf"}, {"title": "leak-notes.pdf"}]
    out = _which_one_line(cands)
    assert "Which one: leak-report.pdf or leak-notes.pdf?" in out, out
    assert "I'd go with leak-report.pdf - the most recent one." in out, out


def test_a_delete_question_carries_the_newest_match():
    cands = [{"title": "draft-v3.docx", "side": "ours"},
             {"title": "draft-v2.docx", "side": "ours"},
             {"title": "draft-v1.docx", "side": "ours"}]
    out = _referent_which_line("old draft", cands)
    assert "I found 3:" in out, out
    assert "I'd go with draft-v3.docx - the newest match." in out, out


def test_a_single_candidate_question_still_asks_and_still_picks():
    out = _referent_which_line("old draft",
                               [{"title": "draft-v3.docx", "side": "ours"}])
    assert "Reply yes to go ahead, or no to leave it." in out, out
    assert "I'd go with draft-v3.docx - the only one there." in out, out


def test_a_look_that_found_nothing_invents_no_pick():
    out = _referent_which_line("old draft", [])
    assert "I'd go with" not in out, out
    assert "I won't guess" in out or "I'd be guessing" in out, out


def _capture(app):
    sent = []

    async def _say(text, reply_to=None, path=""):
        sent.append((text, path))

    app._say = _say

    async def _send_and_record(text, reply_to=None, path=""):
        sent.append((text, path))

    app._send_and_record = _send_and_record
    return sent


def test_the_park_question_carries_the_task_running_longest(tmp_path):
    """The one place this is composed inside a turn: two jobs are running and
    he says "park it", so the question has to name a pick he can just take."""
    app, srv = make_app(tmp_path, [])
    app.store.task_create("Deserts table", "make a deserts table")
    app.store.task_create("Goa trip", "plan the Goa trip")
    sent = _capture(app)
    run(app.handle({"text": "park it for now", "message_id": 3}))
    srv.stop()
    line = [t for t, _ in sent if "Which one should I park" in t]
    assert line, sent
    assert "I'd go with Deserts table" in line[0], line[0]
    assert "running longest" in line[0], line[0]
