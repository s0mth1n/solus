"""A route whose window cannot hold the floor is refused, not trimmed.

WHY (main 12-17). The typed rules are behaviour and the tool schemas are the
tools. Measured at the one-builder head: the front message with every droppable
block empty is 19,390 characters and the schema block is 13,212, so an 8k route
has 9,188 characters of room for a message that cannot go below 19,390. The
first version of the fit only recorded that and sent it anyway, which is a turn
that goes out and comes back truncated. A description pass cannot close it
either: descriptions are 4,743 of the 13,212, so halving them saves about 2,300
characters against a 10,202 gap.

So the turn is refused, the record names the numbers and what would have to
change, and the owner hears one sentence instead of a silent failure.
"""

import tempfile

import pytest

from test_core import make_app
from stick import prompts, sysprompt


def _app(full_tokens):
    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    app.store.add_message("chat", "user", "hello")
    app._context_info = lambda: {"full_tokens": full_tokens, "used_tokens": 0,
                                 "source": "estimate"}
    return app, srv


def test_an_8k_route_refuses_and_says_what_it_needs():
    app, srv = _app(8000)
    try:
        with pytest.raises(Exception) as exc:
            app._front_messages("what did i say")
        err = exc.value
        assert type(err).__name__ == "PromptDoesNotFit"
        assert err.window == 8000
        assert err.floor > err.room
        assert err.needs and err.needs > 8000
        said = err.say()
        assert "Nothing was sent" in said
        assert "bigger-window model" in said
    finally:
        srv.stop()


def test_a_16k_route_does_not_refuse():
    app, srv = _app(16000)
    try:
        text = app._front_messages("what did i say")[0]["content"]
        tools = app._tool_block_chars()
        room = sysprompt.budget_chars(16000, tools)
        assert len(text) <= room
        # and it still carries the blocks the floor is made of
        assert "Capabilities of this build" in text
    finally:
        srv.stop()


def test_min_window_is_the_smallest_window_that_holds_the_floor():
    tools = 13212
    floor = 19390
    w = sysprompt.min_window(floor, tools)
    assert sysprompt.budget_chars(w, tools) >= floor
    assert sysprompt.budget_chars(w - 250, tools) < floor
    assert w < 16000          # the floor the ruling sets is comfortably above
    assert sysprompt.min_window(0, tools) is None
    assert sysprompt.min_window(None, tools) is None


def test_the_front_turn_tells_the_chain_the_floor():
    """The pick happens before the request: the turn hands the chain the
    smallest window that would hold it, so a provider under it is not a
    candidate at all."""
    app, srv = _app(16000)
    try:
        text = app._front_messages("what did i say")[0]["content"]
        want = sysprompt.min_window(len(text), app._tool_block_chars())
        assert app.llm.min_context == want, (app.llm.min_context, want)
        assert want and want <= 16000
    finally:
        srv.stop()


def test_the_refusal_names_the_entry_and_two_numbers():
    """Actionable, not "pick a bigger model": what it needs and what the entry
    he would get has, in one sentence."""
    app, srv = _app(8000)
    app.llm.window_shortfall = lambda need: ("nim-main", 8000)
    try:
        with pytest.raises(Exception) as exc:
            app._front_messages("what did i say")
        said = exc.value.say()
        assert "nim-main" in said and "8000" in said
        assert said.count(".") == 1, said        # one sentence
        assert "nothing was sent" in said
    finally:
        srv.stop()
