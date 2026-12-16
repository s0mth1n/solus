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


def test_another_workers_scratch_is_refused_in_the_guard_words(tmp_path):
    """The path guard is the same one list_files uses, and it is driven
    through the tool: another worker's scratch is refused in those words, not
    searched (gate, 12-17)."""
    from types import SimpleNamespace
    from solus import tools
    os.makedirs(tmp_path / "out" / "w7")
    (tmp_path / "out" / "w7" / "secret.md").write_text("the deposit is due\n")
    cfg = SimpleNamespace(data_dir=str(tmp_path), shell_timeout=30,
                          shell_sandbox=False, shell_env_pass=())
    ctx = tools.ToolContext(cfg, None)
    ctx.is_worker = True
    ctx.task_id = 5
    out = run(run_tool("search_files", {"query": "deposit", "path": "out/w7"},
                       ctx, None))
    assert out.startswith("denied:"), out
    assert "another worker's scratch" in out, out
    assert "deposit is due" not in out, out


def test_a_file_over_the_limit_is_counted_and_its_text_never_appears(
        tmp_path, monkeypatch):
    """The 4 MB skip is a limit, not a comment: a file over it is counted as
    skipped and nothing from inside it reaches the answer (gate, 12-17)."""
    from solus import filefind
    app, srv, root = _app(tmp_path, {
        "big.md": "the deposit is due\n" + ("x" * 400),
        "small.md": "the deposit cleared\n"})
    monkeypatch.setattr(filefind, "MAX_FILE_BYTES", 100)
    out = _search(app, query="deposit", path="out/docs")
    srv.stop()
    assert "out/docs/small.md:1:" in out, out
    assert "big.md" not in out, out
    # and the count of what was not read is said
    got = filefind.search(root, "deposit", show_path=app.cfg.data_dir)
    assert got["skipped_big"] == 1, got
    miss = _search(app, query="zzz-nothing", path="out/docs")
    assert "1 over" in miss, miss
