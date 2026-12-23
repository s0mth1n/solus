"""A referent question must not replace a report that has content (main 12-17).

Live: one turn produced a 946-character failure report ("I was unable to
complete this task. Here's what I found and ...") and ended it with a shrug
about "deploy check 8b996b40". The delivery path matched the shrug and sent
"What do you mean by "deploy check 8b996b40"?" instead, so the only real
content in the turn was thrown away and he was asked to explain his own
message: silent about what happened, loud about what we did not understand.

The rule: the question never replaces a report that has content. The report
goes out and the question follows it. A bare shrug is still only a question.
"""
import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from stick import agent  # noqa: E402

HIS_REF = "deploy check 8b996b40"
SHRUG = f'I do not know what "{HIS_REF}" refers to. Say the word and I\'ll try again.'
REPORT = (
    "I was unable to complete this task. Here's what I found and what is "
    "still open.\n\n"
    + "The deploy log shows three runs; the second failed at the migration "
      "step and the third was cancelled. " * 8
    + "\n" + SHRUG
)


def test_a_long_report_survives_the_shrug():
    kept = agent._report_without_the_shrug(REPORT)
    assert kept, "the report is content, and it must survive"
    assert "unable to complete this task" in kept
    assert HIS_REF not in kept, "the shrug line itself is the question's"
    assert len(kept) >= 200


def test_a_bare_shrug_is_still_only_a_question():
    assert agent._report_without_the_shrug(SHRUG) == ""
    assert agent._report_without_the_shrug("") == ""


def test_the_delivery_path_asks_the_helper_before_it_sends_the_question():
    """The helper is worth only what the turn does with it. The question is
    sent at the `_say(_q)` line; the report path has to be decided first, or
    the shrug wins again the way it did on the box."""
    cls = next(o for o in vars(agent).values()
               if inspect.isclass(o) and hasattr(o, "_deliver_inner"))
    src = inspect.getsource(cls._deliver_inner)
    ask_at = src.index("await self._say(_q")
    kept_at = src.index("_report_without_the_shrug")
    assert kept_at < ask_at, "the report must be checked before the question"
    assert "referent_shrug_kept_report" in src
