"""Row 76: a copy of out/ before a worker mutates it, and one way back.

The measured red: write_file refuses to overwrite a file this run has not
read, but the SHELL had no guard at all - one redirect replaced a file and
left exactly one copy on disk, nothing to restore from. A guard on one door
while the other is open is the shape of the funnel bypasses, so the copy is
taken at the one point every tool call passes through.

The store itself is main's stick/checkpoints.py (content-addressed blobs and
an index). This adds the two things it did not have: the trigger point on the
shell and the restore_file tool.
"""
import os
import re

from stick import checkpoints, tools
from stick.tools import run_tool
from test_core import make_app, run


def mk(d, files):
    app, srv = make_app(d, {"front": [{"content": "x"}],
                            "worker": [{"content": "x"}]})
    outd = os.path.join(app.cfg.data_dir, "out")
    os.makedirs(outd, exist_ok=True)
    for name, body in files.items():
        with open(os.path.join(outd, name), "w") as f:
            f.write(body)
    return app, srv, outd


def ctx(app):
    return type("C", (), {
        "data_path": lambda self, p: os.path.join(app.cfg.data_dir, p),
        "files": [], "task_id": 1, "store": app.store, "cfg": app.cfg,
        "trace": lambda *a, **k: None, "bump": lambda *a, **k: None})()


def shell(app, c, cmd):
    return run(run_tool("shell", {"command": cmd}, c, app))


def test_a_shell_redirect_can_be_put_back(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"shopping.md": "- milk\n- bread\n"})
    c = ctx(app)
    f = os.path.join(outd, "shopping.md")
    out = shell(app, c, "printf -- '- milk\\n- eggs\\n' > %s" % f)
    assert not out.startswith("error"), out
    with open(f) as fh:
        assert fh.read() == "- milk\n- eggs\n"      # the shell did overwrite
    line = run(run_tool("restore_file", {"path": "shopping.md"}, c, app))
    assert line.startswith("put out/shopping.md back"), line
    with open(f) as fh:
        assert fh.read() == "- milk\n- bread\n"     # the old copy is back
    srv.stop()


def test_the_copy_says_which_time_it_is_from(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"notes.md": "old\n"})
    c = ctx(app)
    shell(app, c, "printf new > %s" % os.path.join(outd, "notes.md"))
    line = run(run_tool("restore_file", {"path": "out/notes.md"}, c, app))
    # he is told the file AND the time, so he knows what he is getting back
    assert "out/notes.md" in line
    assert re.search(r"copy taken at \d\d:\d\d on \d+ \w{3}", line), line
    srv.stop()


def test_no_copy_refuses_plainly_and_touches_nothing(tmp_path):
    app, srv, outd = mk(str(tmp_path), {})
    c = ctx(app)
    f = os.path.join(outd, "fresh.md")
    with open(f, "w") as fh:
        fh.write("made this turn\n")
    line = run(run_tool("restore_file", {"path": "fresh.md"}, c, app))
    assert line.startswith("There is no earlier copy of out/fresh.md"), line
    assert "nothing to put back" in line
    with open(f) as fh:
        assert fh.read() == "made this turn\n"      # refused, not adjacent
    srv.stop()


def test_the_size_cap_is_a_refusal_not_a_silent_skip(tmp_path, monkeypatch):
    app, srv, outd = mk(str(tmp_path), {"big.md": "x" * 500})
    monkeypatch.setattr(tools, "_CHECKPOINT_CAP_BYTES", 100)
    c = ctx(app)
    out = shell(app, c, "printf y >> %s" % os.path.join(outd, "big.md"))
    # the command still ran, and he is told no copy was kept - so he does not
    # believe the file can be put back
    assert "no copy of out/ was kept before this command" in out, out
    assert "cannot be undone" in out
    line = run(run_tool("restore_file", {"path": "big.md"}, c, app))
    assert line.startswith("There is no earlier copy"), line
    srv.stop()


def test_one_copy_per_turn(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"a.md": "1\n"})
    c = ctx(app)
    shell(app, c, "printf 2 > %s" % os.path.join(outd, "a.md"))
    shell(app, c, "printf 3 > %s" % os.path.join(outd, "a.md"))
    # one copy of the turn's starting content, not one per command
    assert len(checkpoints.versions(app.cfg.data_dir, "out/a.md")) == 1
    srv.stop()


def test_restore_refuses_a_path_outside_out(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"a.md": "1\n"})
    c = ctx(app)
    shell(app, c, "printf 2 > %s" % os.path.join(outd, "a.md"))
    for bad in ("../config.yaml", "/etc/passwd"):
        line = run(run_tool("restore_file", {"path": bad}, c, app))
        assert line.startswith("error: name the file inside out/"), line
    # an empty path is caught one door earlier, by the required-argument gate
    line = run(run_tool("restore_file", {"path": ""}, c, app))
    assert "missing one required argument: path" in line, line
    srv.stop()


def test_a_real_worker_turn_puts_the_file_back(tmp_path):
    """The whole way through the loop: the worker shells over the file and
    then asks for it back in the same turn."""
    import asyncio
    outd = os.path.join(str(tmp_path), "out")
    os.makedirs(outd, exist_ok=True)
    with open(os.path.join(outd, "shopping.md"), "w") as f:
        f.write("- milk\n- bread\n")
    script = {"front": [
                  {"tool_calls": [("delegate_task", {
                      "title": "fix the list",
                      "brief": "rewrite shopping.md, then put it back"})]},
                  {"content": "on it"}],
              "worker": [
                  {"tool_calls": [("shell", {
                      "command": "printf -- '- milk\\n- eggs\\n' > %s"
                                 % os.path.join(outd, "shopping.md")})]},
                  {"tool_calls": [("restore_file", {
                      "path": "shopping.md"})]},
                  {"content": "put it back\nSTATUS: DONE"}]}
    app, srv = make_app(str(tmp_path), script)

    async def go():
        d = asyncio.ensure_future(app._delivery_loop())
        try:
            await app.handle({"text": "rewrite the shopping list, then put it "
                                      "back", "message_id": 1})
            for _ in range(200):
                r = app.store.db.execute(
                    "SELECT status FROM tasks WHERE id=1").fetchone()
                if r and r["status"] in ("done", "failed", "blocked"):
                    break
                await asyncio.sleep(0.05)
        finally:
            d.cancel()
            srv.stop()

    run(go())
    with open(os.path.join(outd, "shopping.md")) as f:
        assert f.read() == "- milk\n- bread\n"
