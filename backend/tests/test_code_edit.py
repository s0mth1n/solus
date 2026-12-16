import ast
import asyncio
import os
import types

import pytest

from solus import codepatch as cp

SRC = '''def add(a, b):
    return a - b


def double(n):
    return n * 2
'''

FIXED = '''def add(a, b):
    return a + b


def double(n):
    return n * 2
'''


def _file(tmp_path, text=SRC, name="calc.py"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def _run(coro):
    """One coroutine, one loop of its own.

    The thread's current event loop is whatever an earlier test left behind,
    and a test that ran before this one with asyncio.run() leaves none at all
    - which is how a file that passes on its own failed in a full run.
    """
    return asyncio.run(coro)


class _App:
    def __init__(self, grant=True):
        self.grant = grant
        self.cards = []

    async def _ask_request(self, summary, action_key="", park_front=False):
        self.cards.append(summary)
        return self.grant

    def trace(self, *a, **k):
        pass


def _ctx(tmp_path):
    return types.SimpleNamespace(
        store=types.SimpleNamespace(kv_get=lambda k, d=None: d,
                                    kv_set=lambda k, v: None),
        cfg=types.SimpleNamespace(data_dir=str(tmp_path)),
        data_path=lambda p: os.path.join(str(tmp_path), p))


# ---- the region must be there, exactly once ------------------------------

def test_the_edit_lands_and_the_file_still_parses(tmp_path):
    p = _file(tmp_path)
    said = cp.edit(p, "    return a - b\n", "    return a + b\n")
    assert said["applied"] is True
    assert open(p).read() == FIXED
    assert "return a + b" in said["diff"]


def test_a_region_that_is_not_there_is_refused_and_nothing_is_written(
        tmp_path):
    p = _file(tmp_path)
    with pytest.raises(cp.EditError) as e:
        cp.edit(p, "    return a * b\n", "    return a + b\n")
    assert "not in the file" in str(e.value)
    assert open(p).read() == SRC


def test_a_region_that_appears_twice_is_refused(tmp_path):
    p = _file(tmp_path)
    with pytest.raises(cp.EditError) as e:
        cp.edit(p, "    return ", "    return  # ")
    assert "appears 2 times" in str(e.value)
    assert open(p).read() == SRC


def test_an_empty_region_is_refused(tmp_path):
    p = _file(tmp_path)
    with pytest.raises(cp.EditError):
        cp.edit(p, "   ", "x")


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(cp.EditError) as e:
        cp.plan(str(tmp_path / "nope.py"), "a", "b")
    assert "no file at" in str(e.value)


def test_a_huge_file_is_refused(tmp_path):
    p = tmp_path / "big.py"
    p.write_text("# " + ("xxxxxxxxxx" * 10 + "\n") * 25000, encoding="utf-8")
    with pytest.raises(cp.EditError) as e:
        cp.plan(str(p), "x", "y")
    assert "too big" in str(e.value)


# ---- the diff he is shown ------------------------------------------------

def test_the_diff_has_context_and_both_sides(tmp_path):
    p = _file(tmp_path)
    d = cp.plan(p, "    return a - b\n", "    return a + b\n")["diff"]
    assert d.startswith("--- a/calc.py")
    assert "+++ b/calc.py" in d
    assert "-    return a - b" in d
    assert "+    return a + b" in d
    assert "def double(n):" in d          # the context line


# ---- a file that stops parsing is put back -------------------------------

def test_an_edit_that_breaks_the_syntax_is_reverted(tmp_path):
    p = _file(tmp_path)
    said = cp.edit(p, "    return a - b\n", "    return a + \n")
    assert said["applied"] is False
    assert said["reverted"] is True
    assert "not parsing" in said["why"]
    assert open(p).read() == SRC           # exactly as it was


def test_the_original_file_is_untouched_by_a_revert(tmp_path):
    p = _file(tmp_path)
    before = open(p).read()
    cp.edit(p, "    return n * 2\n", "    return n * \n")
    assert open(p).read() == before
    assert not os.path.exists(p + ".solus-edit")   # no temp left behind


def test_an_unknown_language_is_not_claimed_to_be_checked(tmp_path):
    p = _file(tmp_path, "some text\n", "notes.txt")
    said = cp.edit(p, "some text", "other text")
    assert said["applied"] is True
    assert "does not declare a test command" in cp.render(said)


# ---- tests after the edit ------------------------------------------------

def test_a_named_test_command_runs_and_passes(tmp_path):
    p = _file(tmp_path)
    said = cp.edit(p, "    return a - b\n", "    return a + b\n",
                   test="python3 -c 'import calc; assert calc.add(1,2)==3'")
    assert said["tests"]["ran"] is True
    assert said["tests"]["ok"] is True
    assert "The tests passed." in cp.render(said)


def test_a_failing_test_leaves_the_change_in_place_and_says_so(tmp_path):
    p = _file(tmp_path)
    said = cp.edit(p, "    return a - b\n", "    return a + b\n",
                   test="python3 -c 'raise SystemExit(1)'")
    assert said["tests"]["ran"] is True
    assert said["tests"]["ok"] is False
    assert open(p).read() == FIXED           # the change stays
    text = cp.render(said)
    assert "The tests failed" in text
    assert "still in place" in text


def test_a_discoverable_test_command_is_found(tmp_path):
    # the repo's own declaration, not just the presence of a file: a bare
    # [project] table says nothing about how this project runs its tests
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
        encoding="utf-8")
    p = _file(tmp_path)
    assert cp.test_command(p) == "python -m pytest -q"


def test_no_test_command_is_found_in_a_bare_folder(tmp_path):
    assert cp.test_command(_file(tmp_path)) == ""


def test_a_test_command_that_writes_to_git_is_refused_not_run(tmp_path):
    got = cp.run_tests("git commit -am 'x'", str(tmp_path))
    assert got["ran"] is False
    assert "committing is your call" in got["why"]


def test_a_missing_runner_is_not_reported_as_a_failing_test(tmp_path,
                                                            monkeypatch):
    """'No module named pytest' says nothing about his code, so it must not
    come back as a test failure."""
    class R:
        returncode = 1
        stdout = ""
        stderr = "/usr/bin/python: No module named pytest"
    monkeypatch.setattr(cp.subprocess, "run", lambda *a, **k: R())
    got = cp.run_tests("python -m pytest -q", str(tmp_path))
    assert got["ran"] is False
    assert "not available here" in got["why"]


# ---- nothing here touches git --------------------------------------------

def test_no_git_write_verb_is_issued_anywhere_on_this_path():
    """A source-level proof: the edit path cannot commit, stage or push."""
    banned = {"add", "commit", "push", "stash", "tag", "reset", "checkout",
              "switch", "merge", "rebase", "clean", "restore"}
    for mod in (cp,):
        tree = ast.parse(open(mod.__file__, encoding="utf-8").read())
        for node in ast.walk(tree):
            # no "git" literal may be assembled into a command
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                low = node.value.lower()
                if "git" in low:
                    words = set(low.replace("'", " ").split())
                    assert not (words & banned), node.value
    src = open(cp.__file__, encoding="utf-8").read()
    assert "subprocess" in src
    # the only shell-out is the syntax checker and the test command
    assert src.count("subprocess.run(") == 2


# ---- the tool: one file, a card, then the edit ---------------------------

def test_the_tool_shows_the_diff_before_writing(tmp_path):
    from solus import tools
    p = _file(tmp_path)
    app = _App(grant=True)
    out = _run(tools._edit_code({"path": p, "old": "    return a - b\n",
                                 "new": "    return a + b\n"},
                                _ctx(tmp_path), app))
    assert app.cards, "the diff was never shown"
    assert "-    return a - b" in app.cards[0]
    assert "Changed calc.py." in out
    assert open(p).read() == FIXED


def test_the_tool_writes_nothing_when_he_says_no(tmp_path):
    from solus import tools
    p = _file(tmp_path)
    out = _run(tools._edit_code({"path": p, "old": "    return a - b\n",
                                 "new": "    return a + b\n"},
                                _ctx(tmp_path), _App(grant=False)))
    assert out.startswith("denied:")
    assert open(p).read() == SRC


def test_the_tool_refuses_a_region_that_is_not_there(tmp_path):
    from solus import tools
    p = _file(tmp_path)
    out = _run(tools._edit_code({"path": p, "old": "nope", "new": "x"},
                                _ctx(tmp_path), _App()))
    assert out.startswith("error:")
    assert open(p).read() == SRC


def test_several_files_are_refused_with_a_message(tmp_path):
    from solus import tools
    a = _file(tmp_path, name="a.py")
    b = _file(tmp_path, name="b.py")
    out = _run(tools._edit_code({"paths": [a, b], "old": "x", "new": "y"},
                                _ctx(tmp_path), _App()))
    assert "one file at a time" in out
    out2 = _run(tools._edit_code({"path": a + "," + b, "old": "x",
                                  "new": "y"}, _ctx(tmp_path), _App()))
    assert "more than one file" in out2
    assert open(a).read() == SRC and open(b).read() == SRC


def test_the_tool_is_registered():
    from solus import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"edit_code": _edit_code' in src
    assert "never commits, stages or pushes" in src
