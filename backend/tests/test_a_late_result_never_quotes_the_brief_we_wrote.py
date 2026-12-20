"""#292: the late marker names his ask, never the brief the app wrote.

An ask that names prices has its brief replaced before the task runs
(`_REC_BRIEF`, then his question under "His question: "). That is by design.
What was not is the late-result marker quoting that brief back at him:

    This answers your earlier message about the Answer his question with ONE
    named pick in the first sentence - here it is.

- the first thing he reads on a result that lands a few seconds late, which is
the common case, because he keeps typing while a job runs. The marker is right
when the brief is his own words ("compare three laptops" reads as "about the
comparison of three laptops"), so the defect is that a brief the app
substituted was used as if he had said it.

The fix reads the brief for his part: the text after "His question:", cut at
its first clause, because the rest of that sentence is the shape he asked for
("and give me a table"). A brief the app wrote with no such part gets no label
at all, and the marker falls back to naming the message it answers.
"""
from solus.agent import Solus, _REC_BRIEF

REPLY = "Three laptop: 3 rows."
HIS_ASK = ("compare three laptops under 60000 rupees and give me a table "
           "with the prices")
BRIEF = _REC_BRIEF + "\n\nHis question: " + HIS_ASK


def _marked(brief, his_text=""):
    a = object.__new__(Solus)
    a._last_answered_mid = 0
    a.trace = lambda *args, **kw: None
    a._tt = lambda: ({}, {1: his_text} if his_text else {})
    a._note_answered(2)                 # turn two answered before turn one
    return a._late_reply_marked(REPLY, 1, task_brief=brief)


def test_a_late_result_names_his_ask_and_not_the_brief_we_wrote():
    out = _marked(BRIEF, HIS_ASK)
    assert out == ("This answers your earlier message about the comparison of "
                   "three laptops under 60000 rupees - here it is.\n\n"
                   + REPLY), out
    for leak in ("Answer his question", "ONE named pick", "His question"):
        assert leak not in out, out


def test_a_brief_we_wrote_with_no_his_words_quotes_nothing():
    """No "His question:" part and no message text: the marker says only that
    the result is for the earlier message, rather than quoting our
    instruction as though it were his ask."""
    out = _marked(_REC_BRIEF)
    assert out == "This answers your earlier message.\n\n" + REPLY, out


def test_a_brief_that_is_his_own_words_is_unchanged():
    """The path the existing markers ride on: nothing here changed for him."""
    out = _marked("compare three laptops", "compare three laptops")
    assert out == ("This answers your earlier message about the comparison of "
                   "three laptops - here it is.\n\n" + REPLY), out
