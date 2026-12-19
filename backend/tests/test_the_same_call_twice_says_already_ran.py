"""Rule 65 (VISION, Doing): the same tool call twice in one job returns
"already ran" rather than running again.

`agent.py:34130` keys a call on its name and arguments, and a repeat of a call
that already succeeded gets "You already ran this exact call" instead of a
second execution. Nothing pinned it: the repeat guard had no test, so a change
that removed it would have left the suite green and doubled every search a
stuck model asked for.

Pinned here through the worker's own path, with the search provider faked, so
the assertion is on both halves: the model is told, and the tool ran once.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from test_fixes import make_app, run  # noqa: E402
from search_fake import install_fake_search  # noqa: E402

QUERY = "free llm apis"


def test_a_repeated_call_is_refused_and_runs_once(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {
        "front": [],
        "worker": [
            {"tool_calls": [("web_search", {"query": QUERY})]},
            {"tool_calls": [("web_search", {"query": QUERY})]},
            {"content": "OpenRouter is the free one."},
        ]})
    prov = install_fake_search(
        monkeypatch, app.cfg,
        results=["OpenRouter free models - https://openrouter.ai/docs"])
    tid = app.store.task_create("Research", "research free llm apis")
    try:
        run(app._worker_run(tid, "Research", "research free llm apis"))
    finally:
        srv.stop()
    tool_msgs = [m.get("content") or "" for r in srv.requests
                 for m in r.get("messages") or [] if m.get("role") == "tool"]
    assert any("You already ran this exact call" in t for t in tool_msgs), \
        tool_msgs
    assert len(prov.calls) == 1, prov.calls
