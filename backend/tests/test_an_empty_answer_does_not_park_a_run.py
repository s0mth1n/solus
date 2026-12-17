"""An empty answer costs a nudge, not a minute of parks (12-17).

Measured on a worker whose model answered nothing every time: twelve
`worker_provider_wait` events at retry_after 5 before the run reached its
forced final - a minute of the owner's time spent on a model that had
already decided to say nothing.

The cause was at the exception boundary, not in the ladder. `chat()` raises
`AllProvidersDown` when the model answers nothing, and the worker's handler
read every one of those as a rate limit and slept on it. The ladder itself
was already fast: two empties and it stops walking the chain, because the
next model would most likely do the same.

What is pinned here is the edge, not the function: the run is driven through
`_worker_run`, so the test reaches the handler that was wrong. It asserts
three things - no park at all, the report nudge that the loop already had,
and a run that still ends partial rather than done.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

from test_fixes import make_app, run  # noqa: E402


def test_a_worker_that_answers_nothing_does_not_park(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [{"content": ""}], "front": []})
    tid = app.store.task_create("Quiet job", "make the thing")
    started = time.monotonic()
    run(app._worker_run(tid, "Quiet job", "make the thing"))
    elapsed = time.monotonic() - started
    srv.stop()
    log = ""
    try:
        with open(app._log_path, encoding="utf-8") as f:
            log = f.read()
    except OSError:
        pass
    assert "worker_provider_wait" not in log, (
        "an empty answer was parked as if it were a rate limit")
    assert "worker_empty_nudge" in log, "the report nudge never ran"
    # the bite: with the park back, this run takes twelve 5s waits
    assert elapsed < 5.0, f"the run spent {elapsed:.1f}s on an empty answer"


def test_a_worker_that_answers_nothing_still_ends_partial(tmp_path):
    """The state the existing row pins must not change with the park gone."""
    app, srv = make_app(tmp_path, {"worker": [{"content": ""}], "front": []})
    tid = app.store.task_create("Quiet job", "make the thing")
    run(app._worker_run(tid, "Quiet job", "make the thing"))
    srv.stop()
    import json
    row = app.store.task_get(tid)
    assert row["status"] != "done", row["status"]
    outcome = json.loads(app.store.kv_get(f"task_outcome:{tid}") or "{}")
    assert outcome.get("stop_reason") == "steps", outcome
