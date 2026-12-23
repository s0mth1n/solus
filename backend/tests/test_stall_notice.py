"""The stall notice says it is still working, not the user's own words back.

Live 12-15, burst of four: a merged four-part ask produced one notice at 81s
reading "Still on it - i need a plan for the weekend in pune with two friends
and... is taking longer than usual." The notice spliced his own message into
the middle of a fixed sentence, so it read as garbled text rather than as
"still working". The user's turn text is never a name for what is running.
"""
from stick.agent import _stall_notice_text


def test_a_plain_stall_line_never_repeats_the_users_own_text():
    text = "i need a plan for the weekend in pune with two friends and a budget of 5000"
    line = _stall_notice_text([], text)
    assert text not in line
    assert "weekend in pune" not in line
    assert "Still on it" in line
    assert line.endswith(".")


def test_a_running_task_still_gets_named():
    line = _stall_notice_text(["find flights to delhi"], "")
    assert "find flights to delhi" in line
    assert line.endswith("taking longer than usual.")


def test_a_bracketed_internal_tag_is_not_a_name():
    line = _stall_notice_text(["[2 messages, handle each]"], "")
    assert "2 messages" not in line
    assert "Still on it" in line
