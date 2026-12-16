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


@pytest.mark.parametrize("field", ["path", "access", "host"])
def test_each_extra_field_the_app_shows_is_escaped(field):
    """Driven through the helper, so a mutation that puts the raw value back
    fails here - the escaping used to be inline in _ask_approval, where
    nothing could see it."""
    out = Solus._card_extra({field: "/etc/a\u202eb", "other": "/etc/a\u202eb"})
    assert field in out, out
    assert "\u202e" not in out[field], out
    assert "\\u202e" in out[field], out
    assert "other" not in out, "a field the app does not show was carried anyway"


def test_the_payload_label_is_the_escaped_copy():
    """The head sentence escaped the label and the payload did not, so the
    approval event carried the raw one."""
    out = Solus._card_label("task\u202e name")
    assert "\u202e" not in out, out
    assert "\\u202e" in out, out
    assert Solus._card_label("Write to रिपोर्ट") == "Write to रिपोर्ट"
