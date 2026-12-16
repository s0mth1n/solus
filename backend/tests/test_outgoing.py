"""One funnel for every text that leaves for him.

Five guards added in five places means a text can leave with four of the five
applied and nobody able to say which order they ran in. This file holds the
funnel to its promises: a stated order, each guard seeing the last one's
output, one registration to add a guard, no change to a text nobody has
anything to say about, and no send path that goes around it.
"""
import ast
import os

import pytest

from solus import outgoing, scoreline
from test_core import make_app, run

EXPECTED = ["ids", "date_conflict", "claim", "score"]


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _last(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


# ---------- the order ----------

def test_the_guards_run_in_the_stated_order():
    assert outgoing.order() == EXPECTED


def test_each_guard_sees_what_the_last_one_produced():
    seen = []

    def first(text, ctx):
        seen.append(("first", text))
        return text + " [first]"

    def second(text, ctx):
        seen.append(("second", text))
        return text + " [second]"

    outgoing.register("t_first", first, before="score")
    outgoing.register("t_second", second, before="score")
    try:
        out, changed = outgoing.apply("start")
    finally:
        outgoing.unregister("t_first")
        outgoing.unregister("t_second")
    assert changed == ["t_first", "t_second"]
    assert out == "start [first] [second]"
    # the second guard saw the first guard's output, not the original
    assert seen == [("first", "start"), ("second", "start [first]")]


def test_one_registration_is_the_whole_change():
    def shout(text, ctx):
        return text.replace("quiet", "LOUD")

    outgoing.register("t_shout", shout, kinds=("text", "caption"))
    try:
        assert outgoing.order()[-1] == "t_shout"
        assert outgoing.apply("a quiet word")[0] == "a LOUD word"
        assert outgoing.apply("a quiet word", kind="caption")[0] == "a LOUD word"
        # a card carries a command and is not in this guard's kinds
        assert outgoing.apply("a quiet word", kind="card")[0] == "a quiet word"
    finally:
        outgoing.unregister("t_shout")
    assert "t_shout" not in outgoing.order()


def test_a_guard_that_raises_never_costs_him_the_text():
    def broken(text, ctx):
        raise RuntimeError("guard is broken")

    outgoing.register("t_broken", broken)
    try:
        out, changed = outgoing.apply("still here")
    finally:
        outgoing.unregister("t_broken")
    assert out == "still here" and changed == []


def test_a_text_no_guard_touches_comes_out_unchanged():
    text = "Fare Rs 4,800 on 2026-12-18, page 12 of 100, 3 of 5 rows checked."
    out, changed = outgoing.apply(text)
    assert out == text and changed == []


def test_a_card_does_not_get_the_id_scrubber():
    """A card carries a command verbatim; "#12" in it is part of the
    command, not our bookkeeping."""
    text = "Run: rm -rf /tmp/build #12"
    assert outgoing.apply(text, kind="card")[0] == text


# ---------- the funnel in the live path ----------

def test_one_text_trips_two_guards_and_both_are_applied(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._say("Task #42 is done. The project scores 52 out of 100."))
    finally:
        srv.stop()
    text = _last(app)
    assert "#42" not in text and "your task" in text.lower(), text   # ids
    assert "52 out of 100" not in text and "43.0 out of 100" in text, text
    assert "not fresh" in text, text                                  # score


def test_a_caption_goes_through_the_same_funnel(tmp_path):
    app, srv = _app(tmp_path)
    f = tmp_path / "r.txt"
    f.write_text("x")
    try:
        run(app._say_document(str(f), caption="The score is 52 out of 100."))
    finally:
        srv.stop()
    assert "43.0 out of 100" in app.tg.captions[-1]


def test_a_card_goes_through_the_same_funnel(tmp_path):
    app, srv = _app(tmp_path)
    try:
        run(app._say("Project score: 52 out of 100.", buttons=[("Ok", "a")]))
    finally:
        srv.stop()
    assert "43.0 out of 100" in _last(app)


# ---------- nobody goes around it ----------

def test_every_send_goes_through_the_funnel():
    """A path added later cannot skip the guards: any send that carries text
    has to be inside `_say` or one of the caption funnels, and the caption
    funnels have to come through `_caption`."""
    src = open(os.path.join(os.path.dirname(scoreline.__file__),
                            "agent.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    funnels = {"_say", "_say_document", "_say_photo", "_say_voice"}
    offenders = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if not isinstance(f, ast.Attribute) or f.attr not in (
                    "send", "send_document", "send_photo", "send_album",
                    "send_voice"):
                continue
            if not (isinstance(f.value, ast.Attribute)
                    and f.value.attr == "tg"):
                continue
            if fn.name in funnels:
                continue
            # a file with no caption carries no text
            if f.attr in ("send_photo", "send_album") and not node.keywords \
                    and len(node.args) <= 1:
                continue
            offenders.append((fn.name, node.lineno, f.attr))
    assert offenders == [], offenders
    # and every caption funnel goes through the one caption guard
    assert src.count("self._caption(caption)") == 3, \
        src.count("self._caption(caption)")
