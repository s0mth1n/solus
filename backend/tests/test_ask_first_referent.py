"""An instruction that names its object only by a description asks which one.

Live defect, found by a model bake-off on the real app (main 12-16, every
model tried but one): he said

    Delete the old draft.

Solus never asked which draft. It started a worker, the worker hunted the
filesystem with list_files, read_file and shell (several calls stopped by the
approval guard), and the reply that reached him thirty seconds later was
"Delete the old draft, researching". Had any file matched, it would have
deleted something he never identified.

"The old draft" is not a name. It is a definite description: a determiner, a
descriptor and a word for the KIND of thing, with nothing in it that picks
one file out. The existing referent guard (REG-178) only knew the classic
vague phrases ("my thing", "the usual", "that one"), so a description with a
noun in it passed straight through and became a search.

What has to hold, and is pinned here:
1. a missing referent produces a question naming the candidates it found,
   never a guess and never a search spree;
2. the look is cheap and bounded, then one question;
3. exactly one candidate is named and confirmed before anything is deleted;
4. no destructive action runs on an unresolved referent, whatever the model
   wants.
"""

import asyncio
import json
import os

import pytest

from test_core import FakeTG, make_app, run
from stick import agent as agent_mod
from stick.agent import Stick
from stick.store import Store
from stick.llm import LLM


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _out(tmp_path, *names):
    """Files in the delivery folder, the one place a draft would be."""
    d = tmp_path / "out"
    d.mkdir(exist_ok=True)
    made = []
    for n in names:
        p = d / n
        p.write_text("a draft\n")
        made.append(str(p))
    return made


def _say(app, text, mid=5):
    run(asyncio.wait_for(app.handle({"text": text, "message_id": mid}), 30))
    return _texts(app)


# ------------------------------------------------- the look, then one question

def test_a_delete_with_no_referent_asks_which_draft(tmp_path):
    """The bake-off's own sentence. No task, no model call, no hunt: one
    question about which draft."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    texts = _say(app, "Delete the old draft.")
    assert texts, "the ask must be answered"
    out = texts[-1]
    assert "which draft" in out.lower(), out
    assert out.count("?") == 1, out
    assert app.store.tasks() == [], "no task: nothing can scan the disk"
    assert srv.requests == [], "the model is not asked to guess either"
    srv.stop()


def test_the_question_names_the_candidates_the_look_found(tmp_path):
    """A cheap look that finds two drafts names both, and asks. It does not
    pick one, and it does not start the worker that would have picked."""
    _out(tmp_path, "essay-draft.md", "notes-draft.md", "groceries.txt")
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    texts = _say(app, "Delete the old draft.")
    out = texts[-1]
    assert "essay-draft.md" in out and "notes-draft.md" in out, out
    assert "groceries.txt" not in out, out
    assert "?" in out, out
    assert app.store.tasks() == [], app.store.tasks()
    assert srv.requests == [], srv.requests
    assert os.path.exists(str(tmp_path / "out" / "essay-draft.md"))
    assert os.path.exists(str(tmp_path / "out" / "notes-draft.md"))
    srv.stop()


def test_one_candidate_is_named_and_confirmed_before_anything_goes(tmp_path):
    """Exactly one draft: say which one it found and confirm. The file is
    still there after the question."""
    _out(tmp_path, "old-draft.md", "groceries.txt")
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    texts = _say(app, "Delete the old draft.")
    out = texts[-1]
    assert "old-draft.md" in out, out
    assert "yes" in out.lower(), out
    assert os.path.exists(str(tmp_path / "out" / "old-draft.md")), \
        "a question is not a delete"
    assert app.store.tasks() == [], app.store.tasks()
    assert srv.requests == [], srv.requests
    srv.stop()


def test_yes_deletes_the_one_file_that_was_named_and_nothing_else(tmp_path):
    """The confirm is the only way to the delete, and it removes exactly the
    file that was named - not the neighbour, not the folder."""
    _out(tmp_path, "old-draft.md", "groceries.txt")
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _say(app, "Delete the old draft.")
    texts = _say(app, "yes", mid=6)
    assert not os.path.exists(str(tmp_path / "out" / "old-draft.md")), texts
    assert os.path.exists(str(tmp_path / "out" / "groceries.txt")), texts
    assert "deleted" in texts[-1].lower(), texts
    srv.stop()


def test_no_leaves_everything_where_it_is(tmp_path):
    _out(tmp_path, "old-draft.md")
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _say(app, "Delete the old draft.")
    texts = _say(app, "no", mid=6)
    assert os.path.exists(str(tmp_path / "out" / "old-draft.md")), texts
    assert "left" in texts[-1].lower(), texts
    srv.stop()


def test_picking_one_of_several_asks_the_confirm_for_that_one(tmp_path):
    """A pick narrows the question to one file; it does not delete it. The
    delete still waits for a yes."""
    _out(tmp_path, "essay-draft.md", "notes-draft.md")
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _say(app, "Delete the old draft.")
    texts = _say(app, "essay-draft.md", mid=6)
    assert "essay-draft.md" in texts[-1], texts
    assert os.path.exists(str(tmp_path / "out" / "essay-draft.md")), texts
    assert os.path.exists(str(tmp_path / "out" / "notes-draft.md")), texts
    _say(app, "yes", mid=7)
    assert not os.path.exists(str(tmp_path / "out" / "essay-draft.md"))
    assert os.path.exists(str(tmp_path / "out" / "notes-draft.md"))
    srv.stop()


def test_a_yes_to_a_list_of_candidates_asks_which_one(tmp_path):
    _out(tmp_path, "essay-draft.md", "notes-draft.md")
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _say(app, "Delete the old draft.")
    texts = _say(app, "yes", mid=6)
    out = texts[-1]
    assert "essay-draft.md" in out and "notes-draft.md" in out, out
    assert os.path.exists(str(tmp_path / "out" / "essay-draft.md"))
    assert os.path.exists(str(tmp_path / "out" / "notes-draft.md"))
    srv.stop()


# ------------------------------------------------------ what is not a referent

def test_a_description_is_a_missing_referent_and_a_name_is_not():
    """The rule in one place: a determiner, descriptors and a word for the
    kind of thing name nothing; a filename, a path or a distinguishing word
    names something."""
    from stick.agent import _missing_referent
    for ask in ("Delete the old draft.",
                "delete that file",
                "remove the last one",
                "delete the previous version",
                "get rid of the old copy"):
        assert _missing_referent(ask), ask
    for ask in ("delete the build folder to free up space",
                "delete notes-draft.md",
                "delete the file out/draft.md",
                "delete the old draft in the reports folder",
                "delete the essay-draft.md I sent you"):
        assert _missing_referent(ask) is None, ask


def test_a_named_file_is_left_to_its_own_lane(tmp_path):
    """A delete that names its file is not held for a question: the guard
    is about descriptions, not about every delete."""
    _out(tmp_path, "notes-draft.md")
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    texts = _say(app, "Delete notes-draft.md.")
    assert texts
    assert "which" not in texts[-1].lower(), texts
    srv.stop()


# ------------------------------------------- the model cannot talk its way in

def test_the_delegate_tool_refuses_a_delete_with_no_referent(tmp_path):
    """Requirement 4: whatever the model wants. A front that tries to hand
    the ask to a worker is refused, and the owner gets the question."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app._current_msg_id = 9
    tok = agent_mod._TURN_TEXT.set("Delete the old draft.")
    try:
        out = run(app._front_tool({"function": {
            "name": "delegate_task",
            "arguments": json.dumps({"title": "Delete the old draft",
                                     "brief": "Delete the old draft."})}}))
    finally:
        agent_mod._TURN_TEXT.reset(tok)
    assert out.lower().startswith("stop"), out
    assert app.store.tasks() == [], app.store.tasks()
    texts = _texts(app)
    assert texts and "draft" in texts[-1].lower(), texts
    srv.stop()


def test_a_worker_started_anyway_asks_instead_of_hunting(tmp_path):
    """The backstop for a task created by a path the front gate does not
    cover: the worker asks, runs no tool, and fails with the question."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    ran = []

    async def go():
        tid = app.store.task_create("Delete the old draft",
                                    "Delete the old draft.", origin_msg=11)
        app.store.kv_set("origin_text",
                         json.dumps({str(tid): "Delete the old draft."}))
        await app._worker_run(tid, "Delete the old draft",
                              "Delete the old draft.")
        return tid

    saved = dict(agent_mod.tools._IMPLS)
    agent_mod.tools._IMPLS.clear()
    for name in ("list_files", "read_file", "shell"):
        agent_mod.tools._IMPLS[name] = (
            lambda args, ctx, app_, _n=name: ran.append(_n) or "x")
    try:
        tid = run(asyncio.wait_for(go(), 30))
    finally:
        agent_mod.tools._IMPLS.clear()
        agent_mod.tools._IMPLS.update(saved)
    assert ran == [], ran
    row = app.store.task_get(tid)
    assert row["status"] == "failed"
    res = app.results.get_nowait()
    assert "draft" in res["text"].lower(), res
    srv.stop()
