"""Row 22: what is in this folder, in one call instead of one call per file.

Measured before this: 301 files cost 301 tool calls and 65,800 characters,
1,500 files cost 1,500 calls and 190,000 characters, and nothing was held
between calls, so the second question about the same folder paid the whole
bill again. Those are the numbers the map has to beat, so the red asserts
them: the map answers in one call, for a fraction of the characters, and a
second call reads nothing.
"""
import builtins
import os

from stick import projindex
from stick.tools import run_tool
from test_core import make_app, run


def tree(app, n_files, per_folder=15, body=("x = 1\n" * 20)):
    root = os.path.join(app.cfg.data_dir, "out", "proj")
    made = 0
    i = 0
    while made < n_files:
        sub = os.path.join(root, "pkg%02d" % i)
        os.makedirs(sub, exist_ok=True)
        for j in range(min(per_folder, n_files - made)):
            with open(os.path.join(sub, "mod%02d.py" % j), "w") as f:
                f.write(body)
            made += 1
        i += 1
    return root


def ctx(app):
    return type("C", (), {
        "data_path": lambda self, p: os.path.join(app.cfg.data_dir, p),
        "files": [], "task_id": 1, "store": app.store, "cfg": app.cfg,
        "trace": lambda *a, **k: None, "bump": lambda *a, **k: None})()


def count_reads(monkeypatch, root):
    """How many files under root get opened for reading."""
    got = {"n": 0}
    real = builtins.open

    def counting(file, mode="r", *a, **k):
        if "r" in str(mode) and isinstance(file, str) and root in file:
            got["n"] += 1
        return real(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", counting)
    return got


def test_one_call_beats_one_call_per_file(tmp_path, monkeypatch):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    root = tree(app, 150)
    c = ctx(app)
    # what it costs today: read every file to answer the question
    chars = 0
    for dp, _dn, fs in os.walk(root):
        for f in fs:
            rel = os.path.relpath(os.path.join(dp, f), app.cfg.data_dir)
            chars += len(run(run_tool("read_file", {"path": rel}, c, app)))
    answer = run(run_tool("project_map", {"path": "out/proj"}, c, app))
    assert not answer.startswith("error"), answer
    assert "150 files" in answer
    # one answer, and a fraction of the characters the old path pushed in
    assert len(answer) < chars / 10, (len(answer), chars)
    assert "pkg00/" in answer and "files" in answer
    srv.stop()


def test_the_second_question_reads_nothing(tmp_path, monkeypatch):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    root = tree(app, 40)
    c = ctx(app)
    run(run_tool("project_map", {"path": "out/proj"}, c, app))
    got = count_reads(monkeypatch, root)
    run(run_tool("project_map", {"path": "out/proj"}, c, app))
    assert got["n"] == 0, "it re-read files that had not changed"
    # change one file and only that one is read again
    with open(os.path.join(root, "pkg00", "mod00.py"), "w") as f:
        f.write("y = 2\n" * 30)
    run(run_tool("project_map", {"path": "out/proj"}, c, app))
    assert got["n"] == 1, got["n"]
    srv.stop()


def test_the_answer_says_what_it_is_not_showing(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    tree(app, 250, per_folder=5)
    c = ctx(app)
    answer = run(run_tool("project_map", {"path": "out/proj"}, c, app))
    assert "250 files" in answer
    assert "left out" in answer and "showing 40 of 50 folders" in answer
    srv.stop()


def test_find_looks_up_a_name_without_reading_bodies(tmp_path, monkeypatch):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    root = tree(app, 30)
    c = ctx(app)
    run(run_tool("project_map", {"path": "out/proj"}, c, app))
    got = count_reads(monkeypatch, root)
    answer = run(run_tool("project_map", {"path": "out/proj",
                                          "find": "mod07"}, c, app))
    assert got["n"] == 0, "a name lookup read file bodies"
    assert answer.startswith("2 files match"), answer
    assert "mod07.py" in answer
    srv.stop()


def test_a_file_that_vanishes_leaves_the_map(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    root = tree(app, 10)
    c = ctx(app)
    run(run_tool("project_map", {"path": "out/proj"}, c, app))
    os.unlink(os.path.join(root, "pkg00", "mod00.py"))
    answer = run(run_tool("project_map", {"path": "out/proj"}, c, app))
    assert "9 files" in answer, answer
    srv.stop()


def test_list_files_says_how_many_it_left_out(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    tree(app, 150)
    c = ctx(app)
    answer = run(run_tool("list_files", {"path": "out/proj"}, c, app))
    # it used to print 100 of 150 and say nothing about the other 50
    assert "150 files" in answer
    assert "showing 100" in answer and "50 left out" in answer
    assert "project_map" in answer          # and it says where to go instead
    srv.stop()


def test_a_small_folder_claims_nothing_it_left_out(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    tree(app, 12)
    c = ctx(app)
    answer = run(run_tool("list_files", {"path": "out/proj"}, c, app))
    assert "12 files" in answer and "left out" not in answer
    srv.stop()
