"""Streamed model text is text he reads, before the final reply exists.

A delta and a reasoning chunk go to the app as they land. The final reply goes
through the outgoing guards, but the stream does not, so model text quoting a
tool result - a path with a bidi override in it - reaches the app unescaped
until the guarded reply arrives, and if the turn is stopped it never arrives.
"""
import pytest

from test_core import make_app


class _App:
    def __init__(self):
        self.events = []

    def emit(self, type_, **kw):
        self.events.append((type_, kw))


@pytest.mark.parametrize("kind", ["delta", "reasoning"])
def test_streamed_text_cannot_carry_a_bidi_override(tmp_path, kind):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.appapi = _App()
    try:
        app._emit_app(kind, text="see /etc/a\u202eb.conf")
    finally:
        srv.stop()
    assert app.appapi.events, "nothing was emitted"
    _, kw = app.appapi.events[0]
    assert "\u202e" not in kw["text"], kw
    assert "\\u202e" in kw["text"], kw


def test_streamed_text_that_is_ordinary_is_untouched(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.appapi = _App()
    try:
        app._emit_app("delta", text="the file is /home/x/रिपोर्ट (2).txt")
    finally:
        srv.stop()
    assert app.appapi.events[0][1]["text"] == "the file is /home/x/रिपोर्ट (2).txt"


def test_another_event_kind_is_not_rewritten(tmp_path):
    """Only the two kinds that carry model text: an approval event's fields
    have their own pass, and rewriting them here would run it twice."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.appapi = _App()
    try:
        app._emit_app("approval", command="a\u202eb")
    finally:
        srv.stop()
    assert app.appapi.events[0][1]["command"] == "a\u202eb"


def _fake_solus(sent, **attrs):
    """A Solus whose only real part is the streaming closure in _chat."""
    import asyncio
    from types import SimpleNamespace
    from solus.agent import Solus

    async def inner(msgs, **kw):
        kw["_on_delta"]("the report says 4 files, and here is the list")
        return {"content": "x"}

    base = dict(_emit_app=lambda type_, **kw: sent.append((type_, kw)),
                appapi=object(), llm=SimpleNamespace(fast=False),
                _chat_inner=inner, _hold_front_text=False,
                _front_live_tool=False, _delegated_this_turn=False)
    base.update(attrs)
    fake = SimpleNamespace(**base)
    asyncio.run(Solus._chat(fake, [], _stream_app=True))
    return fake


def test_a_delegated_turn_streams_no_partial_text_to_the_app():
    """The task's own report is the answer. The model still streams the text
    it was writing when it handed off, and none of it may reach the app as a
    delta, or he reads a half-sentence that the report then contradicts."""
    sent = []
    _fake_solus(sent, _delegated_this_turn=True)
    assert not [e for e in sent if e[0] == "delta"], sent


def test_an_ordinary_turn_does_stream_partial_text():
    """The other half of the rule, so the test above cannot pass by the
    stream being dead: an ordinary turn does reach the app as it lands."""
    sent = []
    _fake_solus(sent)
    assert [e[1]["text"] for e in sent if e[0] == "delta"] == \
        ["the report says 4 files, and here is the list"], sent
