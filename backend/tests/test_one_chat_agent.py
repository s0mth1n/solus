"""One chat agent, no mode switches (D of the no-commands work).

Four jobs used to be commands: /new, /style, /compress and the project
switching behind /project. /compress and /context are automatic already (the
worker loop compacts, the context report is built on demand); this file is
about the other two, and about the state that used to be a mode.

What is proven here:

- a silence longer than `topic_gap_hours` writes the topic marker /new wrote,
  with nothing typed, once for that silence;
- the model can mark a subject change itself (mark_new_topic), through a real
  turn, and that marker goes through the same writer;
- the voice file is used from the next turn on when it changes, with nothing
  typed;
- a message that files something under a project leaves nothing behind that
  changes how the next, unrelated message is read.

Every job is driven two ways, through `app.handle`, and `Stick._command` is
made to raise for the whole file: a test here cannot pass by reaching the
command surface this work is removing. No live credential, no network.
"""

import asyncio
import os
from datetime import datetime, timedelta

import pytest

from clockpin import IST, pin_both
from test_core import make_app, run
from stick import tools
from stick.agent import Stick


# ---- the whole file is off the command surface -------------------------

@pytest.fixture(autouse=True)
def _no_command_path(monkeypatch):
    """`_command` raises: these tests can only pass through the plain path.

    The shared rule of the six-part plan: the reply and the store are what a
    test asserts, and a slash handler is not a route it may take. A test that
    needed one would fail here rather than pass on the wrong path.
    """
    async def _boom(self, text, item, cmd):        # noqa: ANN001
        raise AssertionError(
            f"_command was reached with {cmd!r}: this job has no command path")

    monkeypatch.setattr(Stick, "_command", _boom)


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _watch_boundaries(app):
    """Every boundary marker the app writes, in order, with its label."""
    seen = []
    orig = app._emit_app

    def spy(type_, **kw):
        if type_ == "boundary":
            seen.append(kw.get("text") or "")
        return orig(type_, **kw)

    app._emit_app = spy
    return seen


def _say(app, text, message_id):
    run(asyncio.wait_for(app.handle({"text": text,
                                     "message_id": message_id}), 30))


def _rows(app):
    return app.store.db.execute(
        "SELECT role, content, ts FROM messages WHERE session='chat'"
        " ORDER BY id").fetchall()


# ---- 1. a long silence is a new topic ----------------------------------

@pytest.mark.parametrize("words", [
    "what is the weather like where I am",
    "how much have I spent on model calls today",
])
def test_a_long_gap_marks_a_new_topic(tmp_path, monkeypatch, words):
    """Seven hours of silence, then a message: one marker, nothing typed.

    The marker is what /new wrote - the same `_boundary`, the same row, the
    same label - so the chat, its summary and every memory stay as they are.
    The clock is pinned on both sides of the gap: a test that only pinned the
    far side would pass on code that marked every turn.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "Morning."},
                                             {"content": "Here you go."}]})
    marks = _watch_boundaries(app)
    app.store.remember("fact", "the bike is a Himalayan 450")
    start = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
    pin_both(monkeypatch, app, start)
    _say(app, "morning", 11)
    assert marks == [], "the first thing he says is not a change of subject"

    # seven hours later: past the six-hour default, no keyword anywhere
    pin_both(monkeypatch, app, start + timedelta(hours=7))
    _say(app, words, 12)
    assert marks == ["New topic"], marks
    # AND IT KEEPS THE THREAD AND EVERY MEMORY. That was /new's promise, and
    # test_help_new.py pinned it against the command; the marker is what
    # remains reachable, so the assertion moved here with its subject.
    kept = " ".join(str(r["content"]) for r in _rows(app))
    assert "morning" in kept, kept
    assert "Himalayan" in app.store.recall("what bike do I have")[0]
    srv.stop()


def test_a_gap_inside_the_default_is_the_same_topic(tmp_path, monkeypatch):
    """The other side of the edge: five hours is still the same subject."""
    app, srv = make_app(tmp_path, {"front": [{"content": "Morning."},
                                             {"content": "Still here."}]})
    marks = _watch_boundaries(app)
    start = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
    pin_both(monkeypatch, app, start)
    _say(app, "morning", 11)
    pin_both(monkeypatch, app, start + timedelta(hours=5))
    _say(app, "what is the weather like where I am", 12)
    assert marks == [], marks
    srv.stop()


def test_one_silence_is_marked_once(tmp_path, monkeypatch):
    """A second message in the same quiet stretch is not a second marker.

    After a long gap the chat is new again, and the two messages after it are
    one conversation: the marker belongs to the change of subject, not to
    every message that follows a silence.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "Morning."},
                                             {"content": "One."},
                                             {"content": "Two."}]})
    marks = _watch_boundaries(app)
    start = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
    pin_both(monkeypatch, app, start)
    _say(app, "morning", 11)
    pin_both(monkeypatch, app, start + timedelta(hours=7))
    _say(app, "how much have I spent on model calls today", 12)
    _say(app, "and what is the weather like where I am", 13)
    assert marks == ["New topic"], marks
    srv.stop()


def test_the_gap_is_a_setting_and_zero_turns_it_off(tmp_path, monkeypatch):
    """`topic_gap_hours` is the setting the spec names, default 6, 0 = off."""
    from stick.config import Config
    import dataclasses
    field = [f for f in dataclasses.fields(Config)
             if f.name == "topic_gap_hours"]
    assert field and field[0].default == 6.0, field

    app, srv = make_app(tmp_path, {"front": [{"content": "Morning."},
                                             {"content": "Later."}]})
    app.cfg.topic_gap_hours = 0
    marks = _watch_boundaries(app)
    start = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
    pin_both(monkeypatch, app, start)
    _say(app, "morning", 11)
    pin_both(monkeypatch, app, start + timedelta(days=2))
    _say(app, "what is the weather like where I am", 12)
    assert marks == [], marks
    srv.stop()


# ---- 2. the model can mark a subject change itself ---------------------

@pytest.mark.parametrize("words,subject", [
    ("actually, let's talk about the wedding instead",
     "the wedding"),
    ("different thing - how do I renew my passport", "the passport"),
])
def test_a_subject_change_the_model_notices_marks_one_topic(
        tmp_path, monkeypatch, words, subject):
    """No owner words are needed: the front calls mark_new_topic, once.

    The call goes through a real turn and the real registry (run_tool ->
    _IMPLS), and it lands on the same writer the idle gap uses, so the app
    has one kind of marker and one meaning for it.
    """
    app, srv = make_app(tmp_path, {"front": {
        11: [{"content": "Morning."}],
        12: [{"tool_calls": [("mark_new_topic", {"subject": subject})]},
             {"content": "Right - here is what I have."}],
    }})
    marks = _watch_boundaries(app)
    pin_both(monkeypatch, app, datetime(2026, 12, 21, 9, 0, tzinfo=IST))
    _say(app, "morning", 11)          # the chat has a subject to change from
    assert marks == []
    _say(app, words, 12)
    assert marks == [f"New topic: {subject}"], marks
    assert any("here is what I have" in t for t in _texts(app)), _texts(app)
    srv.stop()


def test_a_job_never_marks_a_topic_in_his_chat(tmp_path):
    """The marker is a chat act: a worker's call is refused, not run."""
    from stick.tools import _mark_new_topic

    class Ctx:
        is_worker = True

    out = _mark_new_topic({"subject": "the build"}, Ctx(), None)
    assert "not marked" in out, out


# ---- 3. the voice file is used as soon as it changes -------------------

@pytest.mark.parametrize("words", ["good morning",
                                  "i have been thinking about getting a bike"])
def test_a_changed_voice_file_is_used_without_asking(tmp_path, words):
    """Touch the file, and the next turn speaks in it: /style has nothing left
    to do. `_soul()` already re-reads on a changed mtime; this is the test
    that keeps it that way, on a real turn and with the model's own prompt as
    the evidence."""
    app, srv = make_app(tmp_path, {"front": [{"content": "Morning."},
                                             {"content": "Hello."}]})
    pin_both_clock_only = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
    app._local_now = lambda ts=None: pin_both_clock_only
    _say(app, "morning", 11)
    first = srv.requests[-1]["messages"][0]["content"]
    assert "Voice (from SOUL.md):" in first, first[-400:]

    soul = os.path.join(app.cfg.data_dir, "SOUL.md")
    with open(soul, "w", encoding="utf-8") as fh:
        fh.write("Short sentences. No lists. Never say 'certainly'.\n")
    # the mtime has to move, and a coarse filesystem clock can leave it where
    # it was: set it forward explicitly so this tests the product, not the fs
    stamp = os.path.getmtime(soul)
    os.utime(soul, (stamp + 2, stamp + 2))

    _say(app, words, 12)
    second = srv.requests[-1]["messages"][0]["content"]
    assert "Never say 'certainly'" in second, second[-400:]
    assert "No lists" in second, second[-400:]
    srv.stop()


# ---- 4. nothing a message files leaves a mode behind -------------------

@pytest.fixture
def change_tool(monkeypatch):
    """C's `change` tool, stubbed to the shape its spec names.

    The project half of D is proven against the handler C's tool will call
    (`store.todo_add(..., project_id=...)`), because that tool is a different
    lane and not on this tree yet. When C lands, this stub is deleted and the
    test drives the real tool: what it proves - that filing one line under a
    project leaves no current project behind - is a property of the app, not
    of the stub.
    """
    name = "change"
    schema = tools._fn(
        name, "Make a change he asked for in plain words.",
        {"kind": {"type": "string"}, "text": {"type": "string"},
         "project": {"type": "string"}}, ["kind"])

    def _impl(args, ctx, app):
        kind = str(args.get("kind") or "")
        if kind != "todo":
            return f"error: no stub for {kind}"
        text = str(args.get("text") or "").strip()
        pid = None
        project = str(args.get("project") or "").strip()
        if project:
            proj = app.store.project_get(project)
            pid = int(proj["id"]) if proj else None
        tid = app.store.todo_add(text, project_id=pid)
        return f"Todo {tid} added."

    monkeypatch.setattr(tools, "FRONT_TOOLS", list(tools.FRONT_TOOLS) + [schema])
    monkeypatch.setitem(tools._IMPLS, name, _impl)
    monkeypatch.setattr(tools, "UNGROUPED_OK", tools.UNGROUPED_OK | {name})
    return name


@pytest.mark.parametrize("words,next_words", [
    ("add buy a charger to the house move",
     "what is the weather like where I am"),
    ("put batteries on the house move list",
     "how much have I spent on model calls today"),
])
def test_no_mode_is_left_set(tmp_path, monkeypatch, change_tool,
                             words, next_words):
    """A project-named line is filed under the project and nothing else.

    The next message is unrelated, and it is read as unrelated: no row is
    filed, the project keeps exactly the one line it had, and no current
    project is written anywhere for the turn to pick up. That is the whole
    difference between "add X to the house move" and a mode he has to leave.
    """
    app, srv = make_app(tmp_path, {"front": {
        11: [{"tool_calls": [("change", {"kind": "todo",
                                         "text": "buy a charger",
                                         "project": "house move"})]},
             {"content": "Added it to the house move."}],
        12: [{"content": "Here is what I have."}],
    }})
    app.store.project_add("house move")
    pin_both(monkeypatch, app, datetime(2026, 12, 21, 9, 0, tzinfo=IST))
    _say(app, words, 11)

    projects = app.store.project_list()
    assert [p["name"] for p in projects] == ["house move"], projects
    pid = int(projects[0]["id"])
    assert [r["text"] for r in app.store.project_todos(pid)] == [
        "buy a charger"], app.store.project_todos(pid)

    before = len(app.store.todo_list(include_done=True))
    _say(app, next_words, 12)

    # nothing new was filed, and the project did not grow
    assert len(app.store.todo_list(include_done=True)) == before
    assert [r["text"] for r in app.store.project_todos(pid)] == [
        "buy a charger"], app.store.project_todos(pid)
    # and nothing was written that a later turn reads as "the current
    # project": no kv row, and no line in the next turn's prompt
    kv = app.store.db.execute(
        "SELECT k FROM kv WHERE k LIKE '%project%'").fetchall()
    assert [r[0] for r in kv] == [], kv
    prompt = srv.requests[-1]["messages"][0]["content"]
    assert "current project" not in prompt.lower(), prompt[-400:]
    srv.stop()


# ---- 5. the two operator-only reports are CLIs, not chat jobs ----------

def _run_script(args):
    import subprocess
    import sys
    script = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "scripts", "prune_report.py")
    return subprocess.run([sys.executable, script] + args,
                          capture_output=True, text=True, timeout=60)


def _stored_report(tmp_path, report):
    import json
    import sqlite3
    db = sqlite3.connect(os.path.join(str(tmp_path), "solus.db"))
    db.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
    db.execute("INSERT INTO kv VALUES ('last_prune_report', ?)",
               (json.dumps(report),))
    db.commit()
    db.close()


def test_the_prune_report_is_an_operator_cli(tmp_path):
    """What retention last did, printed from the store's own record.

    The plan moves /prune-report out of chat: the numbers are the store's,
    and this command only reads them. It runs no retention of its own - a
    second implementation of the policy is two answers to one question.
    """
    _stored_report(tmp_path, {"messages": 42, "archive": 7,
                              "kept_current_fact_sources": 3,
                              "archive_retention_days": 90})
    out = _run_script(["--data", str(tmp_path)])
    assert out.returncode == 0, out.stderr
    assert "messages = 42" in out.stdout, out.stdout
    assert "kept_current_fact_sources = 3" in out.stdout, out.stdout
    # and it wrote nothing back
    import sqlite3
    db = sqlite3.connect(os.path.join(str(tmp_path), "solus.db"))
    assert db.execute("SELECT COUNT(*) FROM kv").fetchone()[0] == 1
    db.close()


def test_no_stored_report_says_so_and_creates_nothing(tmp_path):
    """A pass that never ran is named, not reconstructed - and a read-only
    command does not create the database it was asked to read."""
    empty = tmp_path / "box"
    empty.mkdir()
    out = _run_script(["--data", str(empty)])
    assert out.returncode == 1, out.stdout
    assert "has not run yet" in out.stdout, out.stdout
    assert not (empty / "solus.db").exists()
