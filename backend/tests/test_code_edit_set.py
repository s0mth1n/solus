import asyncio
import json
import os
import types

import pytest

from stick import codepatch as cp
from stick import editset as es

A = '''def total(prices):
    out = 0
    for p in prices:
        out -= p
    return out
'''
B = '''from demo import total


def test_total():
    assert total([2, 3]) == 5
'''
C = '''def show(n):
    return "n=%s" % n
'''


def _three(tmp_path):
    root = str(tmp_path)
    for name, text in (("demo.py", A), ("tests/test_demo.py", B),
                       ("view.py", C)):
        p = os.path.join(root, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
    return [{"path": os.path.join(root, "demo.py"),
             "old": "        out -= p\n", "new": "        out += p\n"},
            {"path": os.path.join(root, "view.py"),
             "old": '"n=%s" % n', "new": '"n = %s" % n'},
            {"path": os.path.join(root, "tests/test_demo.py"),
             "old": "    assert total([2, 3]) == 5\n",
             "new": "    assert total([2, 3]) == 5\n    assert total([]) == 0\n"}]


def _read(p):
    with open(p, encoding="utf-8") as fh:
        return fh.read()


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


# ---- planned first, shown as one combined diff ---------------------------

def test_the_plan_is_one_diff_with_a_section_per_file(tmp_path):
    got = es.plan(_three(tmp_path), str(tmp_path))
    assert len(got["files"]) == 3
    assert got["diff"].count("--- a/") == 3
    assert "a/demo.py" in got["diff"] and "a/view.py" in got["diff"]
    assert got["changed_lines"] == 5          # 2 in demo, 2 in view, 1 in the test


def test_the_card_states_the_size_before_the_diff(tmp_path):
    got = es.plan(_three(tmp_path), str(tmp_path))
    text = es.render(got)
    first = text.splitlines()[0]
    assert first == "3 files, 5 changed lines:"
    assert text.index("3 files") < text.index("--- a/")


def test_a_region_that_is_not_there_refuses_the_whole_set(tmp_path):
    edits = _three(tmp_path)
    edits[1]["old"] = "this text is not in the file"
    with pytest.raises(es.SetError) as e:
        es.plan(edits, str(tmp_path))
    assert "view.py" in str(e.value)
    assert _read(edits[0]["path"]) == A       # nothing written


def test_a_region_that_is_ambiguous_refuses_the_set(tmp_path):
    p = os.path.join(str(tmp_path), "d.py")
    open(p, "w").write("x = 1\ny = 1\n")
    with pytest.raises(es.SetError) as e:
        es.plan([{"path": p, "old": "= 1\n", "new": "= 2\n"}], str(tmp_path))
    assert "appears 2 times" in str(e.value)


def test_one_file_twice_in_a_set_is_refused(tmp_path):
    edits = _three(tmp_path)
    edits.append(dict(edits[0]))
    with pytest.raises(es.SetError) as e:
        es.plan(edits, str(tmp_path))
    assert "appears twice" in str(e.value)


def test_a_set_over_the_maximum_names_the_number(tmp_path):
    edits = [{"path": "/tmp/x%d.py" % i, "old": "a", "new": "b"}
             for i in range(es.MAX_FILES + 1)]
    with pytest.raises(es.SetError) as e:
        es.plan(edits, str(tmp_path))
    assert str(es.MAX_FILES + 1) in str(e.value)
    assert str(es.MAX_FILES) in str(e.value)
    assert "not touched anything" in str(e.value)


def test_an_empty_set_is_refused(tmp_path):
    with pytest.raises(es.SetError):
        es.plan([], str(tmp_path))


# ---- applied all-or-none -------------------------------------------------

def test_the_whole_set_is_written_and_tests_run_once(tmp_path):
    said = es.edit_set(_three(tmp_path), test="python3 -c 'pass'",
                       root=str(tmp_path))
    assert said["applied"] is True
    assert "out += p" in _read(said["files"][0])
    assert "n = %s" in _read(said["files"][1])
    assert said["tests"]["ran"] is True
    assert said["tests"]["ok"] is True
    assert "The tests passed for the whole set." in es.render_result(said)


def test_a_syntax_failure_in_the_middle_file_puts_every_file_back(tmp_path):
    edits = _three(tmp_path)
    edits[1]["new"] = "def broken(:\n"          # view.py stops parsing
    said = es.edit_set(edits, root=str(tmp_path))
    assert said["applied"] is False
    assert said["reverted"] is True
    assert _read(edits[0]["path"]) == A         # the first one, written, back
    assert _read(edits[1]["path"]) == C
    assert _read(edits[2]["path"]) == B
    assert "put all 3 files back" in said["why"]
    assert "Nothing was changed." in es.render_result(said)


def test_a_crash_mid_set_leaves_every_file_as_it_was(tmp_path, monkeypatch):
    """Killed mid-write: the rollback still runs, and nothing is half done."""
    edits = _three(tmp_path)
    real = cp._write
    calls = {"n": 0}

    def dying(path, text):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt("killed mid-set")
        return real(path, text)

    monkeypatch.setattr(cp, "_write", dying)
    with pytest.raises(KeyboardInterrupt):
        es.edit_set(edits, root=str(tmp_path))
    monkeypatch.setattr(cp, "_write", real)
    # a kill is not an exception the code can catch, so the guarantee is the
    # journal on disk: it exists, and the next entry rolls the set back
    assert os.path.isdir(os.path.join(str(tmp_path), es.JOURNAL))
    back = es.recover(str(tmp_path))
    assert len(back) == 3
    assert _read(edits[0]["path"]) == A
    assert _read(edits[1]["path"]) == C
    assert _read(edits[2]["path"]) == B


def test_a_journal_left_by_a_dead_process_is_rolled_back(tmp_path):
    """The shape a SIGKILL leaves: the journal on disk, no code to run."""
    edits = _three(tmp_path)
    got = es.plan(edits, str(tmp_path))
    jd = es._new_journal(str(tmp_path))
    entries = []
    for i, p in enumerate(got["parts"]):
        with open(os.path.join(jd, "%d.orig" % i), "w",
                  encoding="utf-8") as fh:
            fh.write(p["before"])
        entries.append({"path": p["path"]})
    with open(os.path.join(jd, "manifest.json"), "w",
              encoding="utf-8") as fh:
        json.dump(entries, fh)
    # the "crash": files were half written, then the process died
    for p in got["parts"]:
        open(p["path"], "w").write("HALF WRITTEN\n")
    back = es.recover(str(tmp_path))
    assert len(back) == 3
    assert _read(edits[0]["path"]) == A
    assert _read(edits[1]["path"]) == C
    assert not os.path.exists(os.path.join(str(tmp_path), es.JOURNAL))


def test_a_successful_set_leaves_no_journal(tmp_path):
    es.edit_set(_three(tmp_path), root=str(tmp_path))
    assert not os.path.exists(os.path.join(str(tmp_path), es.JOURNAL))


def test_the_test_result_is_attributed_per_file_when_named(tmp_path):
    edits = _three(tmp_path)
    said = es.edit_set(edits, root=str(tmp_path),
                       test="python3 -c \"print('FAILED "
                            "tests/test_demo.py::test_total')\"")
    assert said["per_file"].get("test_demo.py") == "failed"


def test_no_test_command_means_nothing_is_claimed(tmp_path):
    said = es.edit_set(_three(tmp_path), root=str(tmp_path))
    assert said["tests"]["ran"] is False
    assert "did not run anything to check it" in es.render_result(said)


# ---- nothing here touches git -------------------------------------------

def test_no_git_write_verb_is_issued_by_the_set_path():
    src = open(es.__file__, encoding="utf-8").read()
    for verb in ("git add", "git commit", "git push", "git stash"):
        assert verb not in src
    got = cp.run_tests("git push origin main", "/tmp")
    assert got["ran"] is False


# ---- the tool: one card for the set -------------------------------------

def test_the_tool_shows_one_card_with_the_size_and_the_diff(tmp_path):
    from stick import tools
    edits = _three(tmp_path)
    app = _App()
    out = _run(tools._edit_code_set(
        {"edits": [{"path": e["path"], "old": e["old"], "new": e["new"]}
                   for e in edits], "test": "python3 -c 'pass'"},
        _ctx(tmp_path), app))
    assert len(app.cards) == 1, "one card, not one per file"
    card = app.cards[0]
    assert "3 files, 5 changed lines:" in card
    assert card.count("--- a/") == 3
    assert "Changed 3 files, 5 lines." in out


def test_the_tool_writes_nothing_when_he_says_no(tmp_path):
    from stick import tools
    edits = _three(tmp_path)
    out = _run(tools._edit_code_set(
        {"edits": [{"path": e["path"], "old": e["old"], "new": e["new"]}
                   for e in edits]}, _ctx(tmp_path), _App(grant=False)))
    assert out.startswith("denied:")
    assert _read(edits[0]["path"]) == A


def test_the_tool_refuses_a_set_over_the_maximum(tmp_path):
    from stick import tools
    edits = [{"path": os.path.join(str(tmp_path), "f%d.py" % i),
              "old": "a", "new": "b"} for i in range(es.MAX_FILES + 1)]
    out = _run(tools._edit_code_set({"edits": edits}, _ctx(tmp_path),
                                    _App()))
    assert "at most" not in out and str(es.MAX_FILES) in out
    assert out.startswith("error:")


def test_the_tool_is_registered():
    from stick import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"edit_code_set": _edit_code_set' in src
