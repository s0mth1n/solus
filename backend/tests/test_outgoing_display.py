"""Every text that leaves for him passes one ordered set of guards
(solus/outgoing.py). A reply can quote shell output, a page or a file name, so
it is a display surface too: an invisible or reordering code point in it makes
him read something other than what was produced."""
from solus import outgoing


def test_a_reply_cannot_carry_an_invisible_override():
    text = "the file is /etc/\u202eevil\u202c.conf"
    out, changed = outgoing.apply(text, kind="text")
    assert "\u202e" not in out and "\u202c" not in out, out
    assert "display" in changed, changed


def test_a_caption_is_covered_too():
    out, _ = outgoing.apply("see \u202eevil\u202c", kind="caption")
    assert "\u202e" not in out, out


def test_ordinary_text_and_emoji_are_untouched():
    """Prose mode, not command mode: ZWJ, ZWNJ and variation selectors stay,
    because emoji and scripts such as Persian need them."""
    for text in ("café au lait", "👍\ufe0f done", "می\u200cخواهم", "ls -la"):
        out, changed = outgoing.apply(text, kind="text")
        assert out == text, (text, out)
        assert "display" not in changed, changed
