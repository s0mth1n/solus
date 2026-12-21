"""A line cut at 1400 characters is half a line, not a long one (#532).

Both log writers - store's and bgjob's - did `json.dumps(body)[:1400]`, which
cuts through the JSON itself. The reader that parses log.jsonl then cannot read
the line at all, and the lines that hit the cut are exactly the ones with the
longest field: a traceback, an error string, a command's output. A SIGBUS
leaves no log line, and these lines were being discarded by the writer rather
than lost by the process.

So the two things asserted here are: every line the writers emit parses as
JSON, and a long traceback survives with the frame that RAISED, which is its
last frame and the reason the line exists.
"""
import json

from solus import bgjob
from solus.store import Store

LONG = "x" * 4000


def _raising_traceback() -> str:
    """A real traceback whose LAST frame is the one that raised."""
    def inner():
        raise ValueError("boom from the innermost frame")
    try:
        inner()
    except ValueError:
        import traceback
        return traceback.format_exc()


def _last_line(path) -> str:
    lines = [ln for ln in path.read_text().splitlines() if ln.strip()]
    return lines[-1]


def test_a_store_line_too_long_to_write_whole_is_still_json(tmp_path):
    st = Store(str(tmp_path))
    st._log_line("probe_line", blob=LONG, n=1)
    line = _last_line(tmp_path / "log.jsonl")
    # THE RED ON MAIN IS THIS LINE RAISING: json.decoder.JSONDecodeError on a
    # string cut mid-JSON, not an ImportError on a missing helper.
    body = json.loads(line)
    assert body["event"] == "probe_line"
    assert body["n"] == 1


def test_a_bgjob_line_too_long_to_write_whole_is_still_json(tmp_path):
    bgjob._log_line(str(tmp_path), "probe_bgjob", blob=LONG, n=2)
    body = json.loads(_last_line(tmp_path / "log.jsonl"))
    assert body["event"] == "probe_bgjob"
    assert body["n"] == 2


def test_a_long_traceback_keeps_the_frame_that_raised(tmp_path):
    tb = _raising_traceback()
    st = Store(str(tmp_path))
    st._log_line("turn_error", tb=tb, pad=LONG)
    body = json.loads(_last_line(tmp_path / "log.jsonl"))
    kept = body["tb"]
    assert "ValueError: boom from the innermost frame" in kept, kept
    assert 'in inner' in kept, kept
    assert len(json.dumps(body)) <= 1400, len(json.dumps(body))


def test_a_short_line_is_written_exactly_as_it_was_handed(tmp_path):
    st = Store(str(tmp_path))
    st._log_line("probe_short", a="one", b=2)
    body = json.loads(_last_line(tmp_path / "log.jsonl"))
    assert body["a"] == "one" and body["b"] == 2
