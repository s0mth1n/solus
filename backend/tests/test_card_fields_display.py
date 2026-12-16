"""A card field is text he reads, and it is not built by a sentence builder.

The command on a card has been sanitised since the port. The other fields were
not: the sentence's target and amount, the worker's own words, and the path the
app shows are interpolated straight into what he reads. A bidi override in a
target is the same lie the card's command pass exists to prevent.
"""
import pytest

from solus.agent import Solus


def _sentence(**kw):
    return Solus._card_sentence(**kw)


@pytest.mark.parametrize("field,value", [
    ("target", "/etc/a\u202eb"),
    ("amount", "10\u202e0 rupees"),
    ("wants", "delete the\u202e backup"),
    ("label", "task\u202e name"),
])
def test_a_bidi_control_in_a_card_field_is_escaped(field, value):
    args = {"label": "Task", "kind": "write"}
    args[field] = value
    out = _sentence(**args)
    assert "\u202e" not in out, out
    assert "\\u202e" in out, out


def test_an_ordinary_field_is_shown_as_it_is():
    out = _sentence(label="Task", kind="write", target="/home/x/रिपोर्ट (2).txt")
    assert "/home/x/रिपोर्ट (2).txt" in out, out
    assert "\\u" not in out, out


def test_a_command_card_keeps_its_plain_sentence():
    assert _sentence(label="Task", kind="command") == "Okay to run this?"
