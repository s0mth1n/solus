"""The two behaviours only /prune-report and /todo reached, in plain words.

F of the no-commands plan (12-21) took the dispatcher off the chat path. A
callee check over COMMANDS found behaviours whose only caller was `_command`;
two of them had no phrase and no tool that answered the same question:

- the last retention report (`/prune-report`), and
- the priority tag on a todo he adds (`/todo ... !high`).

Both are local: a report the store already wrote, and a tag on the line he just
typed. A model call for either is the same regression /usage and /context had,
so both are answered here, before any model call, through the same readers the
commands used - `_prune_report_text` and `_todo_priority` + `store.todo_add`.
"""
import asyncio
import json

from test_core import make_app, run


def _texts(app):
    return [str(b) for k, b in app.tg.sent if k == "text"]


def test_the_retention_report_answers_from_plain_words(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.store.kv_set("last_prune_report", json.dumps(
        {"kept_current_fact_sources": 2,
         "kept_uncheckpointed_messages": 1, "messages": 7}))
    try:
        run(app.handle({"text": "what did the prune remove",
                        "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert "Last retention pass kept" in said, said
    assert "2 current or pinned fact-source rows" in said, said
    assert "removed 7 eligible old messages" in said, said
    assert srv.requests == [], "a local report cost a model call"


def test_a_report_that_never_ran_says_so(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        run(app.handle({"text": "prune report", "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert "has not run yet" in said, said
    assert srv.requests == []


def test_a_todo_added_in_plain_words_keeps_its_priority_tag(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        run(app.handle({"text": "add buy a charger to my todos !high",
                        "message_id": 1}))
        said = " ".join(_texts(app))
    finally:
        srv.stop()
    assert "Todo 1 added." in said, said
    row = app.store.todo_list()[0]
    assert row["text"] == "buy a charger", row
    assert row["priority"] == "high", row
    assert srv.requests == [], "adding a todo cost a model call"


def test_a_sentence_that_is_not_a_todo_still_reaches_the_model(tmp_path):
    """The matcher is anchored: only "add X to my list" is taken."""
    app, srv = make_app(tmp_path, {"front": [{"content": "Sure."}],
                                   "worker": []})
    try:
        run(app.handle({"text": "add up the receipts from Tuesday",
                        "message_id": 1}))
    finally:
        srv.stop()
    assert app.store.todo_list() == []
    assert srv.requests, "the sentence was swallowed by the todo matcher"
