"""Recipes: a job he teaches once, then runs by name (rows 80-130).

What these pin:
  * a recipe saved from a REAL turn (the model called the tools; the steps
    come from what ran, not from the model's account of it)
  * `run <name>` in the chat, with the per-step record he reads back
  * the one failure rule: a step that fails STOPS the run, the record names
    the step, and the steps after it do not run
  * the argument, and the refusal when a recipe that takes one gets none
  * "run the tests" is an ordinary sentence, not a recipe
  * a saved recipe does not pick up the previous turn's calls
"""
import asyncio

import pytest

from solus import recipes, tools
from solus.store import Store

from test_core import make_app  # noqa: E402 - the suite's harness


def run(coro):
    return asyncio.run(coro)


def ctx_for(app):
    return tools.ToolContext(app.cfg, app.store)


def say_texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


# ---------- the end-to-end proof: a real turn, saved, then run by name ----------

def test_two_step_recipe_from_a_real_turn_runs_by_name(tmp_path):
    script = [
        # the turn he watches: the model does the job, then saves it
        {"tool_calls": [
            ("remember", {"kind": "note", "text": "the workshop key is in "
                                                  "the blue tin"}),
            ("recall", {"query": "workshop key"}),
            ("recipe_save", {"name": "morning"}),
        ]},
        {"content": "Saved it as morning."},
    ]
    app, srv = make_app(tmp_path, script)
    try:
        run(app.handle({"text": "remember the workshop key is in the blue "
                                "tin, then save that as morning",
                        "message_id": 1}))
        saved = recipes.get(app.store, "morning")
        assert saved is not None, "the turn did not save a recipe"
        assert [s["tool"] for s in saved["steps"]] == ["remember", "recall"]

        # `run morning`: no model turn, the steps he saved
        run(app.handle({"text": "run morning", "message_id": 2}))
        said = say_texts(app)[-1]
        assert "morning" in said
        assert "2 step(s), all done" in said
        assert "1. remember [ok]" in said
        assert "2. recall [ok]" in said

        rows = app.store.db.execute(
            "SELECT name, status FROM recipe_runs ORDER BY id").fetchall()
        assert [tuple(r) for r in rows] == [("morning", "ok")]
        steps = app.store.db.execute(
            "SELECT idx, tool, status FROM recipe_run_steps ORDER BY idx"
        ).fetchall()
        assert [tuple(s) for s in steps] == [(1, "remember", "ok"),
                                             (2, "recall", "ok")]
    finally:
        srv.stop()


# ---------- the failure rule, stated once ----------

def test_a_failed_step_stops_the_run_and_names_itself(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        recipes.save(app.store, "reach", [
            {"tool": "read_file", "args": {"path": "../../etc/hostname"}},
            {"tool": "recall", "args": {"query": "anything"}},
        ])
        out = run(tools.run_tool("recipe_run", {"name": "reach"},
                                 ctx_for(app), app=app))
        assert "stopped at" in out
        assert "step 1" in out and "read_file" in out
        assert "2. recall" not in out, "a step after the failure ran"
        rec = recipes.record(app.store, 1)
        assert rec["status"] == "failed"
        assert len(rec["steps"]) == 1
        assert rec["steps"][0]["status"] == "failed"
        assert rec["steps"][0]["output"].startswith("error")
    finally:
        srv.stop()


# ---------- the argument ----------

def test_argument_fills_the_placeholder_and_is_required(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        recipes.save(app.store, "lookup",
                     [{"tool": "recall", "args": {"query": "{arg} key"}}],
                     argument="what to look up")
        res = run(tools.run_tool("recipe_run",
                                 {"name": "lookup", "argument": "workshop"},
                                 ctx_for(app), app=app))
        assert "1 step(s), all done" in res
        used = app.store.db.execute(
            "SELECT args FROM recipe_run_steps WHERE run_id=1").fetchone()[0]
        assert '"workshop key"' in used
        # no argument: refused before anything runs
        out = run(tools.run_tool("recipe_run", {"name": "lookup"},
                                 ctx_for(app), app=app))
        assert out.startswith("error")
        assert "what to look up" in out
        assert app.store.db.execute(
            "SELECT count(*) FROM recipe_runs").fetchone()[0] == 1
    finally:
        srv.stop()


# ---------- the words that are not a recipe ----------

def test_run_the_tests_is_a_normal_turn(tmp_path):
    app, srv = make_app(tmp_path, [{"content": "Which tests?"}])
    try:
        run(app.handle({"text": "run the tests", "message_id": 1}))
        assert app.store.db.execute(
            "SELECT count(*) FROM recipe_runs").fetchone()[0] == 0
        assert any("Which tests?" in t for t in say_texts(app))
    finally:
        srv.stop()


# ---------- capture belongs to this turn only ----------

def test_capture_does_not_reach_back_to_the_previous_turn(tmp_path):
    app, srv = make_app(tmp_path, [
        {"tool_calls": [("recall", {"query": "x"})]},
        {"content": "done"},
        {"tool_calls": [("recipe_save", {"name": "empty"})]},
        {"content": "nothing to save"},
    ])
    try:
        run(app.handle({"text": "look up x", "message_id": 1}))
        run(app.handle({"text": "save that as empty", "message_id": 2}))
        assert recipes.get(app.store, "empty") is None
    finally:
        srv.stop()


def test_longest_name_wins_over_a_prefix(tmp_path):
    app, srv = make_app(tmp_path, [])
    try:
        recipes.save(app.store, "morning", [{"tool": "recall",
                                             "args": {"query": "a"}}])
        recipes.save(app.store, "morning brief", [{"tool": "recall",
                                                   "args": {"query": "b"}}])
        run(app.handle({"text": "run morning brief", "message_id": 1}))
        row = app.store.db.execute(
            "SELECT name FROM recipe_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row[0] == "morning brief"
    finally:
        srv.stop()
