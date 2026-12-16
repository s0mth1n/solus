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

from solus import tools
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
    assert "outside it" in out, out
    assert bad not in out, f"{bad!r} reached the sentence he reads: {out!r}"


def test_a_zero_width_or_control_character_is_not_shown_raw(tmp_path):
    for ch in ("\u200b", "\u200e", "\ufeff", "\x07"):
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
    from solus.carddisplay import escape_unsafe
    assert escape_unsafe("/etc/a\u202eb.conf") == "/etc/a\\u202eb.conf"
    assert escape_unsafe("/etc/a\u2028b") == "/etc/a\\u2028b"
    assert escape_unsafe("/etc/plain.conf") == "/etc/plain.conf"
    assert escape_unsafe("") == ""
