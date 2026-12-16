"""Find a phrase inside the files, in one call, and say what is not shown.

Measured before this: answering "where did I write about the deposit" meant
list_files and then read_file per file - 1,500 tool calls and 190,000
characters on the tree the project index measured - or the shell, which a
reduced worker does not have. The reply here carries the file, the line and
the matching line, and the count of what it left out.
"""
import os

from solus.tools import run_tool
from test_core import make_app, run


def _app(tmp_path, files):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    root = os.path.join(app.cfg.data_dir, "out", "docs")
    os.makedirs(root, exist_ok=True)
    for name, body in files.items():
        full = os.path.join(root, name)
        os.makedirs(os.path.dirname(full) or root, exist_ok=True)
        mode = "wb" if isinstance(body, bytes) else "w"
        with open(full, mode) as f:
            f.write(body)
    return app, srv, root


def _ctx(app):
    return type("C", (), {
        "data_path": lambda self, p: os.path.join(app.cfg.data_dir, p),
        "files": [], "task_id": 1, "store": app.store, "cfg": app.cfg,
        "trace": lambda *a, **k: None, "bump": lambda *a, **k: None})()


def _search(app, **args):
    return run(run_tool("search_files", args, _ctx(app), app))


def test_the_reply_carries_the_file_the_line_and_the_line_itself(tmp_path):
    app, srv, _root = _app(tmp_path, {
        "notes.md": "first line\nthe deposit is due on friday\nlast\n"})
    out = _search(app, query="deposit", path="out/docs")
    srv.stop()
    assert "out/docs/notes.md:2:" in out, out
    assert "the deposit is due on friday" in out, out
    assert "1 match in 1 file" in out, out


def test_case_does_not_matter_and_every_file_is_searched(tmp_path):
    app, srv, _root = _app(tmp_path, {
        "a.md": "The DEPOSIT cleared\n",
        "b/c.md": "no deposit here\nalso nothing\n"})
    out = _search(app, query="deposit", path="out/docs")
    srv.stop()
    assert "2 matches in 2 files" in out, out
    assert "out/docs/a.md:1:" in out and "out/docs/b/c.md:1:" in out, out


def test_a_capped_answer_says_how_many_it_left_out(tmp_path):
    body = "".join("deposit number %d\n" % i for i in range(60))
    app, srv, _root = _app(tmp_path, {"many.md": body})
    out = _search(app, query="deposit", path="out/docs", limit=10)
    srv.stop()
    assert "60 matches in 1 file" in out, out
    assert "showing 10, 50 left out" in out, out
    assert out.count("many.md:") == 10, out


def test_a_miss_says_so_plainly(tmp_path):
    app, srv, _root = _app(tmp_path, {"a.md": "nothing here\n"})
    out = _search(app, query="deposit", path="out/docs")
    srv.stop()
    assert out == "Nothing in out/docs contains 'deposit'.", out


def test_a_binary_file_is_skipped_and_said_so_when_nothing_else_matches(
        tmp_path):
    app, srv, _root = _app(tmp_path, {"blob.bin": b"\x00\x01deposit\x00"})
    out = _search(app, query="deposit", path="out/docs")
    srv.stop()
    assert "Nothing in out/docs contains 'deposit'" in out, out
    assert "1 binary" in out, out


def test_an_empty_query_is_refused_before_any_walk(tmp_path):
    app, srv, _root = _app(tmp_path, {"a.md": "x\n"})
    out = _search(app, query="   ", path="out/docs")
    srv.stop()
    assert out.startswith("error:"), out
