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


def test_the_variable_branch_is_sanitised_too(tmp_path):
    """The third sentence is built by _confine_tool, which the shell path only
    reaches for some commands, so it is driven directly: it is a separate door
    into the same sentence and it must not be the one left behind."""
    from solus import tools
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    ctx = tools.ToolContext(app.cfg, app.store)
    try:
        line = tools._confine_tool(ctx, "/etc/evil\u202e/x", write=True)
    finally:
        srv.stop()
    assert line, "the variable branch did not answer"
    assert "\u202e" not in line, line


def test_an_ordinary_path_is_still_shown_as_it_is(tmp_path):
    out = _run(tmp_path, "echo x > /etc/passwd")
    assert "/etc/passwd" in out, out
    assert "\\u" not in out, out
