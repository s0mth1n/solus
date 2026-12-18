"""The 30-second receipt says what the run's record backs (main 12-18).

_receipt_later fires on a timer, not on a tool call, and it used to call
_milestone("web_search", ...) with the tool name hardcoded - so "Researching
that now" went out 30 seconds into any run that was still going, whether it
had searched, fetched or read anything or not. The record behind it was
task_live, which backs "still going" and not "researching".

The in-loop milestone is the other half and needs nothing: it is called only
after a tool returned, and for a pdf call only after the call returned
"built ...", so there is no window between the record and the words. Do not
add a guard over that window; there is not one.
"""
from types import SimpleNamespace

from solus.agent import Solus
from solus.store import Store


def _app(tmp_path):
    store = Store(str(tmp_path))
    app = SimpleNamespace(store=store, cfg=SimpleNamespace(
        data_dir=str(tmp_path)), trace=lambda *a, **k: None)
    real = SimpleNamespace(store=store)
    app._worker_acts = lambda tid: Solus._worker_acts(real, tid)
    app._milestone_name = lambda tid, title: Solus._milestone_name(
        real, tid, title)
    return app


def _line(app, kind, tid=None):
    return Solus._milestone_line(app, tid, "that", kind)


def test_a_run_that_has_read_nothing_says_still_on_that(tmp_path):
    app = _app(tmp_path)
    app.store.kv_set("ack_line:7", "1")
    assert Solus._receipt_kind(app, 7) == "working"
    assert _line(app, "working", 7) == "Still on that"


def test_a_run_that_has_searched_says_researching(tmp_path):
    app = _app(tmp_path)
    app.store.kv_set("ack_line:7", "1")
    app.store.audit_add("worker#7", "web_search", "q", ok=True)
    assert Solus._receipt_kind(app, 7) == "web_search"
    assert _line(app, "web_search", 7) == "Researching that now"


def test_a_failed_search_is_not_a_read(tmp_path):
    """A search that came back an error is a row, and not a record of reading
    anything: the run has not researched, it has tried."""
    app = _app(tmp_path)
    app.store.audit_add("worker#7", "web_search", "q", ok=False)
    assert Solus._receipt_kind(app, 7) == "working"


def test_another_tasks_rows_do_not_count(tmp_path):
    app = _app(tmp_path)
    app.store.audit_add("worker#8", "web_search", "q", ok=True)
    assert Solus._receipt_kind(app, 7) == "working"


def test_an_unreadable_record_gets_the_sentence_that_claims_less(tmp_path):
    app = _app(tmp_path)
    app._worker_acts = lambda tid: (set(), False)
    assert Solus._receipt_kind(app, 7) == "working"


def test_a_task_with_no_ack_names_itself_and_still_says_still_on_that(tmp_path):
    app = _app(tmp_path)
    line = _line(app, "working", None)
    assert line.endswith(", still on that"), line
