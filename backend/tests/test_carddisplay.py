"""The ported approval-display sanitiser (Hermes
agent/redact_approval_display.py at f5d5b38): the card must show the bytes
that will run."""
from stick.carddisplay import sanitize_command_for_display as show


def test_a_bidi_override_becomes_visible():
    out = show("echo safe \u202e; rm -rf /x\u202c")
    assert "\u202e" not in out and "\u202c" not in out
    assert "\\u202e" in out and "\\u202c" in out


def test_zero_width_and_control_code_points_are_escaped():
    for ch in ("\u200b", "\u200e", "\x07", "\u00ad"):
        out = show(f"a{ch}b")
        assert ch not in out, repr(ch)
        assert ch.encode("unicode_escape").decode() in out, repr(ch)


def test_ordinary_text_is_untouched():
    for text in ("café au lait", "नमस्ते दुनिया", "emoji 👍 ok", "ls -la"):
        assert show(text) == text


def test_a_padding_run_collapses_but_indentation_survives():
    padded = "echo a" + " " * 40 + "b"
    out = show(padded)
    assert " " * 40 not in out and "whitespace chars" in out
    # real indentation is not padding
    indented = "    echo a\n    echo b"
    assert show(indented) == indented


def test_a_blank_line_run_collapses():
    out = show("echo a\n" + "\n" * 6 + "echo b")
    assert "\n\n\n\n" not in out and "blank lines" in out


def test_a_cut_summary_says_how_much_is_not_shown(tmp_path):
    """The chat card refuses a command over APPROVAL_MAX rather than cutting
    it; the app summary and the pending list used to cut with no indication,
    which is the same lie in a smaller window."""
    from types import SimpleNamespace

    from stick.agent import Stick
    cmd = "echo " + "x" * 200
    out = Stick._card_summary(cmd, 80)
    assert out.endswith("\u27e8+125 characters not shown\u27e9"), out[-40:]
    assert Stick._card_summary("echo hi", 80) == "echo hi"
