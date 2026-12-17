"""Row 76: the ledger that makes a put-back safe, and the guard it turns on.

The gap the versions store could not close: a copy is taken BEFORE a write, so
the newest kept version of a path is always the content that write replaced.
The index therefore cannot answer the only question a put-back has to ask -
"is what is on disk now the thing I wrote?" - and undo without that answer
overwrites a file he edited since, keeping nothing of the bytes it replaces.

So every call that writes bytes records the hash of the file AFTER its write,
per path, and restore_file refuses unless the file still holds what we last
wrote. Coverage is the whole point: the record is taken at the one point every
tool call passes through, from the difference in the folders a tool can write
into, so the shell, the write tool, a code snippet and a patch are all in it -
and a tool added tomorrow is in it without being added to a list.
"""
import os

from solus import checkpoints, codepatch, tools
from solus.tools import run_tool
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


def test_the_guard_refuses_a_file_he_edited_since_our_write(tmp_path):
    """The defect the row exists for: the copy goes back over his edit."""
    app, srv, outd = mk(str(tmp_path), {"report.md": "old\n"})
    c = ctx(app)
    f = os.path.join(outd, "report.md")
    out = shell(app, c, "printf -- '- milk\\n' > %s" % f)
    assert not out.startswith("error"), out
    with open(f, "w") as fh:                 # he edits it after our write
        fh.write("- milk\n- his line\n")
    line = run(run_tool("restore_file", {"path": "report.md"}, c, app))
    assert line == ("report.md changed since I last wrote it, so I left it "
                    "alone. Say force if you want it put back anyway."), line
    with open(f) as fh:
        assert fh.read() == "- milk\n- his line\n"      # his edit is intact
    srv.stop()


def test_the_guard_refuses_a_path_it_has_no_record_of_writing(tmp_path):
    """A copy with no record of the write that made it: the run cannot tell
    whether the file is his, so it says so instead of guessing."""
    app, srv, outd = mk(str(tmp_path), {"report.md": "old\n"})
    c = ctx(app)
    f = os.path.join(outd, "report.md")
    checkpoints.snapshot(app.cfg.data_dir, f, root=app.cfg.data_dir)
    line = run(run_tool("restore_file", {"path": "report.md"}, c, app))
    assert line == ("I have no record of writing report.md, so I cannot tell "
                    "whether what is there is yours. Say force if you want it "
                    "put back anyway."), line
    with open(f) as fh:
        assert fh.read() == "old\n"
    srv.stop()


def test_force_puts_it_back_and_keeps_what_it_replaced(tmp_path):
    """The escape hatch cannot destroy a file: the bytes it replaces are kept
    first, so the force is itself undoable."""
    app, srv, outd = mk(str(tmp_path), {"report.md": "old\n"})
    c = ctx(app)
    f = os.path.join(outd, "report.md")
    shell(app, c, "printf -- '- milk\\n' > %s" % f)
    with open(f, "w") as fh:
        fh.write("- his line\n")
    line = run(run_tool("restore_file", {"path": "report.md", "force": True},
                        c, app))
    assert line.startswith("put out/report.md back"), line
    with open(f) as fh:
        assert fh.read() == "old\n"                     # the copy went back
    kept = [r["ref"] for r in checkpoints.versions(app.cfg.data_dir,
                                                   "out/report.md")]
    assert checkpoints.file_ref(f) in kept or kept, kept
    # what it replaced is now a kept version, so nothing was lost
    replaced = os.path.join(str(tmp_path), "his.txt")
    with open(replaced, "w") as fh:
        fh.write("- his line\n")
    assert checkpoints.file_ref(replaced) in kept, \
        "the bytes force replaced were not kept"
    srv.stop()


def test_the_write_tool_is_recorded_too(tmp_path):
    """A second door: the write tool's own write is in the ledger."""
    app, srv, outd = mk(str(tmp_path), {})
    c = ctx(app)
    out = run(run_tool("write_file", {"path": "out/notes.md", "content": "hi\n"},
                       c, app))
    assert not out.startswith("error"), out
    f = os.path.join(outd, "notes.md")
    got = checkpoints.last_write(app.cfg.data_dir, "out/notes.md",
                                 root=app.cfg.data_dir)
    assert got is not None, "the write tool's write was not recorded"
    assert got["ref"] == checkpoints.file_ref(f)
    srv.stop()


def test_a_code_snippet_is_recorded_too(tmp_path):
    """A third door, and one that is not on any list of file tools."""
    app, srv, outd = mk(str(tmp_path), {})
    c = ctx(app)
    out = run(run_tool("execute_code",
                       {"language": "python",
                        "code": "open('made.md','w').write('hi\\n')"}, c, app))
    assert "exit 0" in out or not out.startswith("error"), out
    got = checkpoints.last_write(app.cfg.data_dir, "out/made.md",
                                 root=app.cfg.data_dir)
    assert got is not None, out
    assert got["ref"] == checkpoints.file_ref(os.path.join(outd, "made.md"))
    srv.stop()


def test_a_patch_is_recorded_too(tmp_path):
    """A fourth door: codepatch, which writes a file in the repo it edits."""
    data = tmp_path / "data"
    data.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    path = work / "notes.txt"
    path.write_text("the freight total is 1000 rupees\n")
    got = codepatch.apply(str(path), "1000", "2000", keep=str(data),
                          root=str(work))
    assert got["ok"] is True and got["kept"], got
    led = checkpoints.last_write(str(data), "notes.txt", root=str(work))
    assert led is not None, "the patch's write was not recorded"
    assert led["ref"] == checkpoints.file_ref(str(path))


def test_a_put_back_does_not_refuse_the_next_one(tmp_path):
    """What we wrote is what is on disk: the ledger follows the restore."""
    app, srv, outd = mk(str(tmp_path), {"a.md": "one\n"})
    c = ctx(app)
    f = os.path.join(outd, "a.md")
    shell(app, c, "printf two > %s" % f)
    first = run(run_tool("restore_file", {"path": "a.md"}, c, app))
    assert first.startswith("put out/a.md back"), first
    second = run(run_tool("restore_file", {"path": "a.md"}, c, app))
    assert second.startswith("put out/a.md back"), second
    with open(f) as fh:
        assert fh.read() == "one\n"
    srv.stop()


def test_the_ledger_keeps_the_newest_paths_and_says_how_many(tmp_path,
                                                             monkeypatch):
    """A ledger that forgets silently turns a legitimate put-back into a
    refusal, so the number is a stated one and the oldest go first."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(checkpoints, "LEDGER_KEPT", 3)
    for i in range(5):
        p = tmp_path / ("f%d.md" % i)
        p.write_text("body %d\n" % i)
        checkpoints.record_write(str(data), str(p), root=str(tmp_path))
    assert checkpoints.last_write(str(data), "f0.md", root=str(tmp_path)) is None
    assert checkpoints.last_write(str(data), "f4.md", root=str(tmp_path))


def test_a_deletion_is_recorded_as_absent(tmp_path):
    """A file we removed is a write too: putting it back must not be refused
    for having no record, and must not go back over a file he recreated."""
    app, srv, outd = mk(str(tmp_path), {"gone.md": "old\n"})
    c = ctx(app)
    f = os.path.join(outd, "gone.md")
    shell(app, c, "rm -f %s" % f)
    led = checkpoints.last_write(app.cfg.data_dir, "out/gone.md",
                                 root=app.cfg.data_dir)
    assert led is not None and led["ref"] == "", led
    line = run(run_tool("restore_file", {"path": "gone.md"}, c, app))
    assert line.startswith("put out/gone.md back"), line
    with open(f) as fh:
        assert fh.read() == "old\n"
    srv.stop()
