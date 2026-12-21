"""A log line that is too long is still a record (#532).

The store and bgjob both wrote `json.dumps(body)[:1400]`, so a line carrying a
long traceback was not shortened, it was broken: `json.loads` fails on it, and
the traceback was lost at the moment it mattered. `log.jsonl` is where a crash
is read from, so the broken line is the one that would have explained it.

The guarantee these tests hold the writers to is **always parseable**. Fitting
inside 1400 characters is the goal, and it holds for real lines - but a body
with many long fields cannot fit at any shortening that leaves it readable,
and the writer must still produce a line that loads. The old code satisfied
the limit by breaking the JSON; the new code keeps the JSON and reports the
shortening inside the fields.
"""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # backend/
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from solus import bgjob, budget, store as store_mod  # noqa: E402


def _long_tb(frames=40):
    out = []
    for i in range(frames):
        out.append(f'  File "/srv/solus/backend/solus/mod{i}.py", line {i + 1},'
                   f" in step_{i}\n    result = do_the_thing({i})")
    out.append('  File "/srv/solus/backend/solus/agent.py", line 4711,'
               " in the_frame_that_raised\n    raise RuntimeError('boom')")
    return "Traceback (most recent call last):\n" + "\n".join(out)


def _last_line(data_dir):
    path = os.path.join(str(data_dir), "log.jsonl")
    with open(path, encoding="utf-8") as f:
        lines = [ln for ln in f.read().splitlines() if ln.strip()]
    assert lines, "nothing was written to log.jsonl"
    return lines[-1]


def test_a_store_line_with_a_long_traceback_parses(tmp_path):
    st = store_mod.Store(str(tmp_path))
    try:
        st._log_line("turn_error", err="it broke", tb=_long_tb())
    finally:
        st.close()
    line = _last_line(tmp_path)
    body = json.loads(line)          # the defect: this raised on a cut line
    assert "the_frame_that_raised" in body["tb"], body["tb"][-400:]
    assert body["event"] == "turn_error"


def test_a_bgjob_line_with_a_long_traceback_parses(tmp_path):
    bgjob._log_line(str(tmp_path), "job_failed", err="it broke", tb=_long_tb())
    line = _last_line(tmp_path)
    body = json.loads(line)
    assert "the_frame_that_raised" in body["tb"], body["tb"][-400:]
    assert body["event"] == "job_failed"


def test_a_line_that_grows_past_the_limit_still_parses_and_fits(tmp_path):
    """#532's own shape: a body that fits, then a field is added and it does not."""
    before = {"event": "turn_end", "detail": "d" * 1200}
    assert len(json.dumps(before)) <= 1400, len(json.dumps(before))
    after = dict(before, extra="e" * 300)
    assert len(json.dumps(after)) > 1400, len(json.dumps(after))

    st = store_mod.Store(str(tmp_path))
    try:
        st._log_line(**after)
    finally:
        st.close()
    line = _last_line(tmp_path)
    json.loads(line)                       # always parseable
    assert len(line) <= 1400, len(line)    # and it fits, for a line like this


def test_a_shortened_field_says_it_was_shortened(tmp_path):
    """An emptied field reads as no value, not as a value that was cut."""
    body = {"event": "x", **{f"f{i}": "v" * 60 for i in range(40)},
            "tb": _long_tb()}
    st = store_mod.Store(str(tmp_path))
    try:
        st._log_line(**body)
    finally:
        st.close()
    written = json.loads(_last_line(tmp_path))   # the pathological case parses
    for k, v in written.items():
        if isinstance(v, str) and k in body and len(body[k]) > 40:
            assert v, f"{k} was emptied instead of shortened"
            if store_mod.is_traceback(body[k]):
                # a traceback is read from the bottom up, so it keeps its tail
                assert "the_frame_that_raised" in v, v[-200:]
            else:
                assert v.endswith("\u2026"), (
                    f"{k} was shortened with no marker: {v!r}")


class _Kv:
    """A store-shaped place to keep the roll record."""

    def __init__(self):
        self.d = {}

    def kv_get(self, key, default=""):
        return self.d.get(key, default)

    def kv_set(self, key, value):
        self.d[key] = value


def test_the_log_file_is_still_bounded(tmp_path):
    """The fix cannot be 'make the limit bigger': the sweep still rotates."""
    path = os.path.join(str(tmp_path), "log.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        f.write("x" * (budget.LOG_MAX_BYTES + 1024) + "\n")
    rolled = budget._log(_Kv(), str(tmp_path), 0.0, False)
    assert rolled.get("rotated_bytes", 0) > budget.LOG_MAX_BYTES, rolled
    assert os.path.exists(path + ".1"), "the file was not rotated"
    assert os.path.getsize(path) == 0, "a fresh file was not opened"
