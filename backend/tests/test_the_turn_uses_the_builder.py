"""The mechanism RUNS, in a file that can fail on a tree without it.

Every test in tests/test_sysprompt.py imports stick.sysprompt at module scope,
so on a tree without that module the whole file errors at collection - which
is not the same thing as a test going red, and it is why a branch can merge
clean with its tests passing and nothing showing that the agent now goes
through the new module. This file imports nothing from it until the test body,
so on such a tree it collects and fails with the assertion below.
"""

import tempfile
from datetime import datetime, timedelta, timezone

from test_core import make_app


def test_the_turn_actually_goes_through_this_module(tmp_path):
    """THE MECHANISM RUNS, not merely exists.

    Every other test here imports stick.sysprompt, so on a tree without it
    they fail at import and on a tree with it they pass whether or not the
    agent calls it - the dead-mechanism shape: a new module, green tests, no
    evidence the product uses it. This one builds the message the turn hands
    the model and asserts it came out of this module's assemble, by watching
    the call rather than by importing the name.

    On a tree where the turn builds its own string this fails with the
    assertion below, which is the sentence worth reading: the message did not
    come from the builder.
    """
    try:
        from stick import sysprompt as _sp
    except ImportError:
        _sp = None
    assert _sp is not None, (
        "the front turn's message does not come from stick.sysprompt: the "
        "module is not here, so nothing can be building the message through "
        "it")

    app, srv = make_app(tempfile.mkdtemp(), [])
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: datetime(2026, 12, 17, 9, 5,
                                              tzinfo=timezone(timedelta(hours=5,
                                                                       minutes=30)))
    app.store.add_message("chat", "user", "hello")
    app._context_info = lambda: {"full_tokens": 32000, "used_tokens": 0,
                                 "source": "estimate"}
    calls = []
    real = _sp.assemble

    def watched(segments, window, *rest):
        calls.append(len(segments))
        return real(segments, window, *rest)

    _sp.assemble = watched
    try:
        system = app._front_messages("what did i say")[0]["content"]
    finally:
        _sp.assemble = real
    srv.stop()
    assert calls, ("the front turn built its system message without calling "
                   "stick.sysprompt.assemble: the message did not come from "
                   "the builder")
    assert calls[0] > 5, "the builder was called with almost no blocks"
    assert "You are Stick" in system
