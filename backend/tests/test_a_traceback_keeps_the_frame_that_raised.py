"""A traceback in the log keeps the frame that RAISED, not the one that
caught it (issue #302).

`Stick.trace` shortened every long string field head-first when a line
passed 1400 characters. A `turn_error`'s `tb` is a traceback, and its tail is
where the exception was raised: the log kept

    File ".../backend/stick/agent.py", line 25680, in _front_turn_body

which is the frame that called the code, and dropped the eight frames below
it. Finding the real one took a phone install and a hand-written probe.

A stack is read from the bottom up when you are looking for a cause, so the
shortening now keeps the deep end of a traceback and the front of everything
else, and it says it cut.
"""
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(__file__))
from test_core import make_app  # noqa: E402

from stick import agent as A  # noqa: E402


def _long_tb(frames: int = 25) -> str:
    """A real traceback, `frames` deep, with a DIFFERENT name per frame.

    Python compresses repeated identical frames ("[Previous line repeated
    N more times]"), which is exactly what a recursion or a chain of lambdas
    produces - and a compressed traceback is short enough that no truncation
    happens, which would make these tests pass without exercising the cut.
    """
    ns: dict = {}
    src = [f"def layer_{i}(x):\n    return layer_{i + 1}(x)\n"
           for i in range(frames)]
    src.append(f"def layer_{frames}(x):\n"
               "    raise LookupError('no time zone found with key "
               "Asia/Calcutta')\n")
    exec("".join(src), ns)
    try:
        ns["layer_0"](None)
    except LookupError:
        return traceback.format_exc()
    return ""


def _lines(path: str) -> list:
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def test_the_log_keeps_the_frame_that_raised(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        tb = _long_tb()
        assert "layer_25" in tb
        # filler that used to be shortened first, so the tb is what survives
        app.trace("turn_error", error="LookupError: no time zone found",
                  tb=tb, pad="x" * 4000)
        ev = [e for e in _lines(app._log_path)
              if e.get("event") == "turn_error"][-1]
        assert len(ev["tb"]) < len(tb), "the cut was never exercised"
        assert "layer_25" in ev["tb"], ev["tb"]
        assert ev["tb"].rstrip().endswith(
            "LookupError: no time zone found with key Asia/Calcutta"), \
            ev["tb"][-200:]
    finally:
        srv.stop()


def test_the_line_still_fits_and_still_parses(tmp_path):
    """The property the shortening exists for: a line that fits and is JSON.
    The test above would pass on a line that had simply stopped truncating."""
    app, srv = make_app(tmp_path, [])
    try:
        app.trace("turn_error", tb=_long_tb(), pad="y" * 5000,
                  more="z" * 5000, and_more="w" * 5000)
        raw = [ln for ln in open(app._log_path, encoding="utf-8")
               if '"turn_error"' in ln][-1]
        assert len(raw.rstrip("\n")) <= 1400, len(raw)
        json.loads(raw)                      # a truncated dump is not JSON
    finally:
        srv.stop()


def test_a_traceback_is_the_last_thing_shortened():
    """Ordinary long fields go first; the traceback is the reason the line
    exists. With the filler gone the tb keeps far more than 80 characters."""
    tb = _long_tb()
    safe = A._fit_trace({"event": "turn_error", "tb": tb,
                         "pad": "x" * 4000}, 1330)
    assert "layer_25" in safe["tb"], safe["tb"]
    assert len(safe["tb"]) > 80, safe["tb"]
    assert len(safe["pad"]) <= 80, len(safe["pad"])


def test_a_long_ordinary_value_still_keeps_its_head():
    """The rule is the value's own shape, not 'always the tail': a command
    line or a path is read from the front."""
    out = A._cut_value("a" * 500 + "TAIL", 80)
    assert out.startswith("a" * 70)
    assert out.endswith("\u2026")
    assert "TAIL" not in out


def test_a_cut_traceback_says_it_was_cut_and_starts_on_a_whole_line():
    out = A._cut_value(_long_tb(), 300)
    assert out.startswith("\u2026")
    assert "layer_25" in out
    # not half a frame: every kept line after the marker starts at a frame
    first = out.split("\n", 1)[1]
    assert first.lstrip().startswith(("File ", "Traceback", "  File")), first
