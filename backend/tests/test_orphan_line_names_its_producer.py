"""Two producers wrote the same event name, and that cost a round of
investigation.

Live 12-18: the box's journal held four `store_orphaned` lines. Establishing
that they came from the alive loop on the pre-fix build, and not from the
store's own reconnect, took reading the fields of each line - the store's line
always carries why/deleted/replaced, the loop's carries only targets - because
the event name was the same for both. A reader should be able to tell who
wrote a line from the name alone.

    store_orphan_seen       the alive loop looked and found the fault
    store_orphaned          the store found it and is about to reconnect
    store_orphan_recorded   the incident is written down, with what was kept
"""

import json
import os

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "ok"}] * 4,
                               "memory": [{"content": "NOTHING"}] * 4,
                               "quick": [{"content": "ok"}] * 4})


def _one_pass(app, ok=True):
    """Run the alive loop exactly once with the store reported orphaned."""
    app.store.orphaned = lambda: {"targets": ["solus.db-wal"]}
    app.store.reopen = lambda why: {"ok": ok, "err": ""}

    def beat(name):
        app._stopping = True          # one pass, then the loop exits

    app._beat = beat
    run(app._alive_loop())


def _events(app):
    path = os.path.join(str(app.store.data_dir), "log.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(ln) for ln in fh if ln.strip()]


def test_the_loop_says_it_saw_the_fault_not_that_the_store_did(tmp_path):
    """The loop is a witness, not the reconnect: its line says so, and it says
    which loop it was, so a reader does not have to compare fields against a
    list of call sites to know what they are looking at."""
    app, srv = _app(tmp_path)
    try:
        _one_pass(app)
    finally:
        srv.stop()
    events = _events(app)
    names = [e.get("event") for e in events]
    assert "store_orphan_seen" in names, (
        "the alive loop did not say it saw the fault under its own name: %r"
        % (names,))
    assert "store_orphaned" not in names, (
        "the alive loop still writes the store's event name, so a reader "
        "cannot tell the witness from the reconnect: %r" % (names,))
    seen = [e for e in events if e.get("event") == "store_orphan_seen"][0]
    assert seen.get("by") == "alive", seen
    assert seen.get("targets"), seen
