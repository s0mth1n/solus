"""A look at the phone screen that fails reaches him once, and the model once
(12-17).

phone_tree and phone_screenshot are one failure from where he sits: he asked to
look at his phone and got nothing. The failure used to be an error string to
the model, once per call, with nothing going to him - so read, tap, read again
on a phone that has gone unreadable produced three error strings for one
problem, and whether he heard anything was the model's choice rather than the
product's.

The three cases below are the shape of a real phone turn: three looks, one
look, and a look that works.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run  # noqa: E402

TREE_FAIL = ("error: the phone returned an unreadable screen tree; "
             "try phone_tree again")
SHOT_FAIL = "error: the phone returned no screenshot"
TREE_OK = "1: FrameLayout [0,0][1080,2400]\n2: Button 'Files'"


class _Phone:
    """A phone whose answer is fixed, so the failure is the only variable."""

    def __init__(self, out):
        self.out = out
        self.calls = []

    async def call(self, name, args, **kw):
        self.calls.append((name, args))
        return self.out


def _app(tmp_path, out):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.phone = _Phone(out)
    said = []

    async def _say(text, **kw):
        said.append(text)
        return True

    app._say = _say
    app._current_msg_id = 1
    app._screen_look_said = {}
    return app, srv, said


def _call(name):
    return {"function": {"name": name, "arguments": json.dumps({})}}


def test_three_failed_looks_say_it_once(tmp_path):
    """Read, tap, read again on a phone that cannot be read is one problem."""
    app, srv, said = _app(tmp_path, TREE_FAIL)
    try:
        outs = [run(app._front_tool(_call("phone_tree"))) for _ in range(3)]
    finally:
        srv.stop()
    assert len(said) == 1, said
    assert said[0] == "I couldn't read your phone's screen just now."
    # the first answer tells the model what happened; the rest do not hand it a
    # fresh error string to pass on
    assert outs[0].startswith("error: the phone returned an unreadable")
    assert "has been told that already" in outs[0]
    for later in outs[1:]:
        assert "already been told this turn" in later, later


def test_one_failed_look_says_it_once(tmp_path):
    app, srv, said = _app(tmp_path, TREE_FAIL)
    try:
        out = run(app._front_tool(_call("phone_tree")))
    finally:
        srv.stop()
    assert said == ["I couldn't read your phone's screen just now."]
    assert out.startswith("error:")


def test_a_look_that_works_says_nothing(tmp_path):
    app, srv, said = _app(tmp_path, TREE_OK)
    try:
        out = run(app._front_tool(_call("phone_tree")))
    finally:
        srv.stop()
    assert said == [], said
    assert out == TREE_OK


def test_each_kind_of_look_has_its_own_line(tmp_path):
    """One could not read the screen, the other could not take the picture:
    a shared sentence that fits neither is worse than two."""
    app, srv, said = _app(tmp_path, SHOT_FAIL)
    try:
        run(app._front_tool(_call("phone_screenshot")))
    finally:
        srv.stop()
    assert said == ["I couldn't take a screenshot of your phone just now."]


def test_the_two_kinds_are_each_said_once_in_one_turn(tmp_path):
    app, srv, said = _app(tmp_path, TREE_FAIL)
    try:
        run(app._front_tool(_call("phone_tree")))
        app.phone.out = SHOT_FAIL
        run(app._front_tool(_call("phone_screenshot")))
        run(app._front_tool(_call("phone_tree")))
        run(app._front_tool(_call("phone_screenshot")))
    finally:
        srv.stop()
    assert said == ["I couldn't read your phone's screen just now.",
                    "I couldn't take a screenshot of your phone just now."]
