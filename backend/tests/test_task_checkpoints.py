"""Row 76: a checkpoint of everything one task changed, and one way back.

restore_file puts back ONE file in out/ from the copy of the turn's start;
nothing answered "undo what the last task changed". Hermes keeps a checkpoint
base per project and prints an undo hint after a change. Ours is per task:
every file a task writes, edits, creates or deletes is recorded with the
bytes it had BEFORE the task first touched it, and task_changes lists those
changes and puts all of them - or one - back. The refusals are the point as
much as the put-back: no copy kept, a file he changed since, a path outside
the folders a task may write, a symlink planted on the way, and the deny
rules all refuse with their reason and touch nothing.

Deletions and workspace writes go through stand-in tools at the same choke
point (run_tool): on this box the shell's landlock wall confines a command to
out/ and refuses rm, so the real shell is used only where it can run here.
"""
import json
import os

from stick import checkpoints, tools
from stick.tools import run_tool
from test_core import make_app, run


def mk(d, files):
    app, srv = make_app(d, {"front": [{"content": "x"}],
                            "worker": [{"content": "x"}]})
    outd = os.path.join(app.cfg.data_dir, "out")
    os.makedirs(outd, exist_ok=True)
    for name, body in files.items():
        p = os.path.join(outd, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(body)
    return app, srv, outd


def ctx(app, task_id=1):
    return type("C", (), {
        "data_path": lambda self, p: os.path.join(app.cfg.data_dir, p),
        "files": [], "task_id": task_id, "store": app.store,
        "cfg": app.cfg, "trace": lambda *a, **k: None,
        "bump": lambda *a, **k: None})()


def shell(app, c, cmd):
    return run(run_tool("shell", {"command": cmd}, c, app))


def changes(app, c, **kw):
    return run(run_tool("task_changes", dict(kw), c, app))


def read(p):
    with open(p) as f:
        return f.read()


def fake_tool(monkeypatch, name, fn):
    """A stand-in tool body at the real choke point: everything around the
    call (the checkpoint before, the record after) is the product's."""
    monkeypatch.setitem(tools._IMPLS, name, lambda a, c, app: fn(a) or "ok")


def test_undo_puts_back_everything_the_last_task_changed(tmp_path,
                                                         monkeypatch):
    app, srv, outd = mk(str(tmp_path), {"a.md": "A\n", "b.md": "B\n"})
    a, b, new = (os.path.join(outd, n) for n in ("a.md", "b.md", "new.md"))
    c = ctx(app, 1)
    out = shell(app, c, "printf edited > %s" % a)
    assert not out.startswith("error"), out
    fake_tool(monkeypatch, "write_file", lambda args: (
        os.unlink(b), open(new, "w").write("made\n")) and None)
    run(run_tool("write_file", {"path": "out/x", "content": "y"}, c, app))
    assert read(a) == "edited" and not os.path.exists(b)

    later = ctx(app, 2)                         # the NEXT task asks for it
    listing = changes(app, later)
    assert listing.startswith("task 1 changed 3 files:"), listing
    assert "out/a.md: edited, can be put back" in listing
    assert "out/b.md: deleted, can be put back" in listing
    assert "out/new.md: created, undo deletes it" in listing

    line = changes(app, later, action="undo")
    assert line.startswith("Undid task 1:"), line
    assert read(a) == "A\n" and read(b) == "B\n"
    assert not os.path.exists(new)
    # a second undo has nothing left to do and says so
    assert "already put back" in changes(app, later, action="undo")
    srv.stop()


def test_one_file_alone(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"a.md": "A\n", "b.md": "B\n"})
    c = ctx(app, 1)
    shell(app, c, "printf 1 > %s; printf 2 > %s" % (
        os.path.join(outd, "a.md"), os.path.join(outd, "b.md")))
    line = changes(app, ctx(app, 2), action="undo", path="out/a.md")
    assert line == "Undid task 1: out/a.md (put back).", line
    assert read(os.path.join(outd, "a.md")) == "A\n"
    assert read(os.path.join(outd, "b.md")) == "2"       # untouched
    srv.stop()


def test_the_copy_is_taken_once_per_task(tmp_path):
    """A file the task edits three times goes back to how HE had it, not to
    the task's second draft."""
    app, srv, outd = mk(str(tmp_path), {"a.md": "his\n"})
    a = os.path.join(outd, "a.md")
    c = ctx(app, 1)
    for body in ("draft1", "draft2", "draft3"):
        shell(app, c, "printf %s > %s" % (body, a))
    c2 = ctx(app, 1)                            # a later turn of the SAME task
    shell(app, c2, "printf draft4 > %s" % a)
    changes(app, ctx(app, 2), action="undo")
    assert read(a) == "his\n"
    srv.stop()


def test_no_copy_kept_is_said_and_refused(tmp_path, monkeypatch):
    app, srv, outd = mk(str(tmp_path), {"big.md": "x" * 400})
    monkeypatch.setattr(checkpoints, "TASK_FILE_MAX_BYTES", 100)
    big = os.path.join(outd, "big.md")
    shell(app, ctx(app, 1), "printf y > %s" % big)
    later = ctx(app, 2)
    listing = changes(app, later)
    assert "out/big.md: edited, cannot be put back: it was over" in listing
    line = changes(app, later, action="undo")
    assert line.startswith("Left alone: out/big.md: no copy was kept"), line
    assert read(big) == "y"                     # refused, nothing written
    srv.stop()


def test_a_file_he_changed_since_is_left_alone_unless_forced(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"a.md": "A\n"})
    a = os.path.join(outd, "a.md")
    shell(app, ctx(app, 1), "printf ours > %s" % a)
    with open(a, "w") as f:
        f.write("his edit since\n")
    later = ctx(app, 2)
    line = changes(app, later, action="undo")
    assert "it changed since the task left it" in line, line
    assert read(a) == "his edit since\n"
    line = changes(app, later, action="undo", force=True)
    assert line.startswith("Undid task 1:"), line
    assert read(a) == "A\n"
    # force kept what it replaced, so the force itself can be undone
    import hashlib
    refs = {r["ref"] for r in checkpoints.versions(app.cfg.data_dir,
                                                   "out/a.md")}
    assert hashlib.sha256(b"his edit since\n").hexdigest() in refs
    srv.stop()


def _row(app, key="task-1"):
    man = checkpoints.read_task(app.cfg.data_dir, key)
    (path, row), = man["changes"].items()
    return man, path, row


def _save(app, man):
    checkpoints._write_task(app.cfg.data_dir, man)


def test_a_symlink_planted_on_the_way_is_refused(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"sub/a.md": "A\n"})
    shell(app, ctx(app, 1), "printf B > %s" % os.path.join(outd, "sub",
                                                            "a.md"))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.md").write_text("B")
    sub = os.path.join(outd, "sub")
    os.unlink(os.path.join(sub, "a.md"))
    os.rmdir(sub)
    os.symlink(str(elsewhere), sub)             # the folder is now a link out
    line = changes(app, ctx(app, 2), action="undo", force=True)
    assert "a link now sits on the way to it" in line, line
    assert (elsewhere / "a.md").read_text() == "B"     # nothing written there
    srv.stop()


def test_a_manifest_that_points_outside_is_refused(tmp_path):
    app, srv, outd = mk(str(tmp_path / "data"), {"a.md": "A\n"})
    shell(app, ctx(app, 1), "printf B > %s" % os.path.join(outd, "a.md"))
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    man, path, row = _row(app)
    row["root"] = str(tmp_path)                 # not a folder a task writes
    row["rel"] = "victim.txt"
    _save(app, man)
    line = changes(app, ctx(app, 2), action="undo", force=True)
    assert "outside the folders a task may change" in line, line
    assert victim.read_text() == "keep me"
    row["root"] = app.cfg.data_dir              # a root that is allowed ...
    row["rel"] = "../victim.txt"                # ... and a name that climbs
    _save(app, man)
    line = changes(app, ctx(app, 2), action="undo", force=True)
    assert "escapes the working directory" in line, line
    assert victim.read_text() == "keep me"
    srv.stop()


def test_the_deny_rules_refuse_a_put_back(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"a.md": "A\n"})
    shell(app, ctx(app, 1), "printf B > %s" % os.path.join(outd, "a.md"))
    man, path, row = _row(app)
    row["rel"] = "log.jsonl"                    # the app's own log
    _save(app, man)
    before = read(os.path.join(app.cfg.data_dir, "log.jsonl"))
    line = changes(app, ctx(app, 2), action="undo", force=True)
    assert line.startswith("Left alone: "), line
    assert read(os.path.join(app.cfg.data_dir, "log.jsonl")).startswith(
        before[:200])
    srv.stop()


def test_the_hint_rides_on_the_first_change_once(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"a.md": "A\n"})
    c = ctx(app, 1)
    first = shell(app, c, "printf 1 > %s" % os.path.join(outd, "a.md"))
    assert "This task changed 1 file; task_changes with action undo puts " \
           "it back" in first, first
    second = shell(app, c, "printf 2 > %s" % os.path.join(outd, "b.md"))
    assert "task_changes" not in second, second
    assert checkpoints.undo_hint(app.cfg.data_dir, "task-1").startswith(
        "This task changed 2 files; task_changes with action undo puts "
        "all 2 back")
    srv.stop()


def test_last_means_the_task_before_this_one(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"a.md": "A\n"})
    shell(app, ctx(app, 1), "printf 1 > %s" % os.path.join(outd, "a.md"))
    me = ctx(app, 2)
    shell(app, me, "printf 2 > %s" % os.path.join(outd, "b.md"))
    # task 2 asking for "last" means task 1, not itself
    assert changes(app, me).startswith("task 1 changed 1 file:")
    assert changes(app, ctx(app, 3)).startswith("task 2 changed 1 file:")
    assert changes(app, ctx(app, 3), task="1").startswith("task 1 changed")
    assert "nothing to undo" in changes(app, ctx(app, 3), task="7")
    assert changes(app, ctx(app, 3), task="../x").startswith("error:")
    srv.stop()


def test_nothing_recorded_is_said_plainly(tmp_path):
    app, srv, outd = mk(str(tmp_path), {})
    line = changes(app, ctx(app, 1), action="undo")
    assert line.startswith("No task has changed a file"), line
    srv.stop()


def test_the_store_keeps_a_task_copy_and_budgets_the_oldest(tmp_path):
    app, srv, outd = mk(str(tmp_path), {"a.md": "A" * 2000,
                                        "b.md": "B" * 2000})
    data = app.cfg.data_dir
    shell(app, ctx(app, 1), "printf 1 > %s" % os.path.join(outd, "a.md"))
    shell(app, ctx(app, 2), "printf 2 > %s" % os.path.join(outd, "b.md"))
    # an ordinary prune must not take a task's copy as unreferenced
    checkpoints.prune(data)
    _m, _p, row = _row(app, "task-1")
    assert os.path.exists(os.path.join(checkpoints._objects(data),
                                       row["before"]))
    # over budget: the OLDEST task gives its copies back, the newest keeps
    # its own, and the list says why rather than offering a failing put-back
    checkpoints.prune(data, budget=3000)
    _m, _p, row1 = _row(app, "task-1")
    _m, _p, row2 = _row(app, "task-2")
    assert row1["before"] is None and row1["why"] == checkpoints.WHY_GIVEN_BACK
    assert row2["before"]
    assert "cannot be put back: its copy was given back" in changes(
        app, ctx(app, 3), task="1")
    srv.stop()


def test_a_command_that_names_a_file_in_his_workspace(tmp_path, monkeypatch):
    """His folder is too big to copy whole, so the copy is of what the
    command names; a file changed without being named is recorded with no
    copy, and the list says so."""
    ws = tmp_path / "work"
    (ws / "proj").mkdir(parents=True)
    notes, other = ws / "proj" / "notes.txt", ws / "proj" / "other.txt"
    notes.write_text("his notes\n")
    other.write_text("other\n")
    monkeypatch.setenv("STICK_WORKSPACE_ROOT", str(ws))
    app, srv, outd = mk(str(tmp_path / "data"), {})

    def body(args):
        notes.write_text("rewritten\n")
        other.write_text("side effect\n")
    fake_tool(monkeypatch, "shell", body)
    c = ctx(app, 1)
    run(run_tool("shell", {"command": "sed -i s/his/x/ %s" % notes}, c, app))
    listing = changes(app, ctx(app, 2))
    assert "proj/notes.txt: edited, can be put back" in listing, listing
    assert "proj/other.txt: edited, cannot be put back: no copy was taken" \
        in listing, listing
    changes(app, ctx(app, 2), action="undo")
    assert notes.read_text() == "his notes\n"
    assert other.read_text() == "side effect\n"
    srv.stop()


def test_the_manifest_name_cannot_climb(tmp_path):
    assert not checkpoints.task_key_ok("../../etc/passwd")
    assert not checkpoints.task_key_ok("task-1/../x")
    assert checkpoints.task_key_ok("task-12")
    assert checkpoints.read_task(str(tmp_path), "../x") is None
    assert json.dumps(checkpoints.list_tasks(str(tmp_path))) == "[]"


def test_a_finished_tasks_scratch_is_not_recreated(tmp_path):
    """A worker's scratch goes when its task ends; putting a file back would
    mean recreating the folder, which restores something nobody reads."""
    app, srv, outd = mk(str(tmp_path), {"sub/a.md": "A\n"})
    shell(app, ctx(app, 1), "printf B > %s" % os.path.join(outd, "sub",
                                                            "a.md"))
    man, path, row = _row(app)
    row["root"] = os.path.join(outd, "sub")      # stand in for the scratch
    row["rel"] = "a.md"
    _save(app, man)
    os.unlink(os.path.join(outd, "sub", "a.md"))
    os.rmdir(os.path.join(outd, "sub"))
    later = ctx(app, 2)
    assert "cannot be put back: the folder it was in is gone" in changes(
        app, later)
    line = changes(app, later, action="undo", force=True)
    assert "the folder it was in is gone" in line, line
    assert not os.path.exists(os.path.join(outd, "sub"))
    srv.stop()
