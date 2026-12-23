"""A path in a refusal is display text.

The sentence's whole job is to say what was refused, and it names the path. A
bidi override or an invisible format character in that path reorders the
sentence around it, so what he reads is not what was refused - and this surface
has no display pass at all, unlike the card and the reply.

The rule here is the path as it will be READ, not what the sandbox accepts: the
sandbox still gets the real bytes.
"""
import asyncio

import pytest

from stick import tools
from test_core import make_app


def _run(tmp_path, command):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        return await tools.run_tool("shell", {"command": command}, ctx, app)
    try:
        return asyncio.run(go())
    finally:
        srv.stop()


UNSAFE = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"


@pytest.mark.parametrize("bad", list(UNSAFE))
def test_a_bidi_control_in_a_refused_path_is_not_shown_raw(tmp_path, bad):
    out = _run(tmp_path, f"echo x > /etc/{bad}evil.conf")
    # THE SENTENCE IS THE RULE, NOT A CLAIM ABOUT THE BOX (#337). Pinned by
    # its own words rather than a fragment: "outside it" was a fragment, and
    # it is exactly what this change replaces, so a fragment here either
    # fails on the new wording or passes on the old one - both wrong.
    assert ("is outside the places I'm allowed to reach. I can read the "
            "system's own read-only folders, and I can only write inside "
            "my workspace.") in out, out
    assert "outside it" not in out, out
    assert bad not in out, f"{bad!r} reached the sentence he reads: {out!r}"


def test_a_zero_width_or_control_character_is_not_shown_raw(tmp_path):
    for ch in ("\u200b", "\ufeff", "\x07", "\x1b"):
        out = _run(tmp_path, f"echo x > /etc/a{ch}b.conf")
        assert ch not in out, f"{ch!r} reached the sentence: {out!r}"


def test_the_variable_branch_is_sanitised_end_to_end(tmp_path):
    """Reachable through a file tool, so it is driven there rather than at the
    unit level: write_file with a path the confinement cannot resolve answers
    with the same sentence, built from the written path."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = asyncio.run(tools.run_tool(
            "write_file", {"path": "/etc/$X/evil\u202e.txt",
                           "content": "x"}, ctx, app))
    finally:
        srv.stop()
    assert "variable" in out, out
    assert "\u202e" not in out, out
    assert "\\u202e" in out, out


def test_an_awkward_real_path_is_shown_as_it_is(tmp_path):
    """The half of the guarantee that protects HIM: a path with a space, a
    parenthesis and a non-ASCII letter must come through the sentence exactly
    as it is. A sanitiser that eats a legitimate filename is not reported as a
    bug - the file just looks wrong."""
    path = "/etc/रिपोर्ट (2) final.txt"
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = asyncio.run(tools.run_tool(
            "write_file", {"path": path, "content": "x"}, ctx, app))
    finally:
        srv.stop()
    assert path in out, out
    assert "\\u" not in out and "\\x" not in out, out


def test_the_builder_on_its_own(tmp_path):
    """Both kinds of coverage on purpose: the tool paths prove the door a
    person goes through is covered, and this proves the builder itself, so a
    branch no tool can reach is still exercised and a change to the class list
    shows up here rather than only in a sentence."""
    from stick.carddisplay import escape_unsafe
    assert escape_unsafe("/etc/a\u202eb.conf") == "/etc/a\\u202eb.conf"
    assert escape_unsafe("/etc/a\u2028b") == "/etc/a\\u2028b"
    assert escape_unsafe("/etc/a\x00b") == "/etc/a\\x00b"   # NUL, pylint E2514
    assert escape_unsafe("/etc/a\x1bb") == "/etc/a\\x1bb"   # ESC, pylint E2513
    assert escape_unsafe("/etc/plain.conf") == "/etc/plain.conf"
    assert escape_unsafe("") == ""


def test_left_to_right_mark_is_escaped_in_a_path(tmp_path):
    """pylint leaves U+200E out because it cannot hide source code. A PATH is a
    value, not a sentence: /etc/a<LRM>b and /etc/ab are different files that
    read identically, so the reader has to be able to tell them apart."""
    out = _run(tmp_path, "echo x > /etc/a\u200eb.conf")
    assert "\u200e" not in out, out
    assert "\\u200e" in out, out


def test_the_other_invisible_non_joiners_are_still_escaped(tmp_path):
    """The Cf class, less the two joiners a real name may carry. SOFT HYPHEN
    and WORD JOINER hide text exactly as the bidi controls do and are in no
    script's name, so exempting them would have been the class rule's cost
    without its reason."""
    for ch in ("\u00ad", "\u2060"):
        out = _run(tmp_path, f"echo x > /etc/a{ch}b.conf")
        assert ch not in out, f"{ch!r} reached the sentence: {out!r}"


def test_a_joiner_in_a_real_name_survives(tmp_path):
    """ZWNJ and ZWJ change how a word renders in Persian and Devanagari, so a
    path with one is a real path."""
    path = "/etc/می\u200cخواهم\u200dनमस्ते.txt"
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        out = asyncio.run(tools.run_tool(
            "write_file", {"path": path, "content": "x"}, ctx, app))
    finally:
        srv.stop()
    assert path in out, out


def test_the_prose_path_keeps_left_to_right_mark():
    """The other side of the decision: in prose LRM is part of the text and RTL
    scripts use it, so the reply pass leaves it alone while the path pass
    escapes it. Two rules, both named where they are made."""
    from stick.carddisplay import sanitize_command_for_display as show
    assert "\u200e" in show("a\u200eb", prose=True)
