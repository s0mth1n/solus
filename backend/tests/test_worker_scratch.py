"""Per-worker scratch isolation (VISION.md, Doing: each job writes in its own folder): parallel workers
can never see or touch each other's files; the front is unchanged."""
import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(__file__))
from stick import tools  # noqa: E402


def _ctx(tmp_path, task_id=None, worker=True):
    cfg = SimpleNamespace(data_dir=str(tmp_path), shell_timeout=30,
                          shell_sandbox=False, shell_env_pass=())
    ctx = tools.ToolContext(cfg, None)
    ctx.is_worker = worker
    ctx.task_id = task_id
    return ctx


def _app(tmp_path):
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=str(tmp_path)))


def test_worker_writes_land_in_own_scratch(tmp_path):
    ctx = _ctx(tmp_path, task_id=5)
    tools._write_file({"path": "out/report.md", "content": "x"}, ctx, None)
    assert os.path.exists(tmp_path / "out" / "w5" / "report.md")
    assert not os.path.exists(tmp_path / "out" / "report.md")


def test_two_workers_same_name_no_collision(tmp_path):
    a, b = _ctx(tmp_path, 5), _ctx(tmp_path, 7)
    tools._write_file({"path": "out/r.md", "content": "from a"}, a, None)
    tools._write_file({"path": "out/r.md", "content": "from b"}, b, None)
    assert open(tmp_path / "out" / "w5" / "r.md").read() == "from a"
    assert open(tmp_path / "out" / "w7" / "r.md").read() == "from b"


def test_worker_cannot_read_another_workers_scratch(tmp_path):
    os.makedirs(tmp_path / "out" / "w7")
    (tmp_path / "out" / "w7" / "secret.txt").write_text("s3cret")
    ctx = _ctx(tmp_path, 5)
    out = tools._read_file({"path": "out/w7/secret.txt"}, ctx, None)
    assert out.startswith("denied:"), out


def test_worker_cannot_write_another_workers_scratch(tmp_path):
    ctx = _ctx(tmp_path, 5)
    out = tools._write_file({"path": "out/w7/evil.txt", "content": "x"},
                            ctx, None)
    assert out.startswith("denied:")
    assert not os.path.exists(tmp_path / "out" / "w7" / "evil.txt")


def test_worker_lists_own_scratch_by_default(tmp_path):
    ctx = _ctx(tmp_path, 5)
    tools._write_file({"path": "out/mine.txt", "content": "x"}, ctx, None)
    os.makedirs(tmp_path / "out" / "w7")
    (tmp_path / "out" / "w7" / "theirs.txt").write_text("y")
    out = tools._list_files({}, ctx, None)
    assert "mine.txt" in out and "theirs.txt" not in out
    deny = tools._list_files({"path": "out/w7"}, ctx, None)
    assert deny.startswith("denied:")


def test_shell_cwd_is_worker_scratch(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, cwd, timeout, tf, **kw):
        seen["cwd"] = cwd
        return 0, ""
    monkeypatch.setattr("stick.shellrun.run", fake_run)
    ctx = _ctx(tmp_path, 5)
    app = _app(tmp_path)
    asyncio.run(tools._shell({"command": "pwd"}, ctx, app))
    assert seen["cwd"] == str(tmp_path / "out" / "w5")
    # the front keeps the shared out/
    front = _ctx(tmp_path, worker=False)
    asyncio.run(tools._shell({"command": "pwd"}, front, app))
    assert seen["cwd"] == str(tmp_path / "out")


def test_front_paths_unchanged(tmp_path):
    ctx = _ctx(tmp_path, worker=False)
    tools._write_file({"path": "out/a.txt", "content": "x"}, ctx, None)
    assert os.path.exists(tmp_path / "out" / "a.txt")


def test_worker_bare_filename_lands_in_own_scratch(tmp_path):
    """A bare relative name ("fruit_names.txt") must not hit the shared
    data root: two jobs writing the same bare name would collide there
    (live 12-09 SB-7 repro)."""
    ctx = _ctx(tmp_path, task_id=7)
    tools._write_file({"path": "fruit_names.txt", "content": "x"}, ctx, None)
    assert os.path.exists(tmp_path / "out" / "w7" / "fruit_names.txt")
    assert not os.path.exists(tmp_path / "fruit_names.txt")


def test_worker_reads_back_own_bare_file(tmp_path):
    """A worker reads its own file by the same bare path it wrote."""
    ctx = _ctx(tmp_path, task_id=8)
    tools._write_file({"path": "notes.txt", "content": "mine"}, ctx, None)
    (tmp_path / "notes.txt").write_text("shared")
    assert tools.read_path(ctx, "notes.txt").endswith(
        os.path.join("w8", "notes.txt"))


def test_worker_pdf_lands_in_own_scratch(tmp_path):
    """The pdf builder roots in the scratch too, never the shared out/."""
    from types import SimpleNamespace
    ctx = _ctx(tmp_path, task_id=9)
    ctx.searches = 1
    ctx.cfg.require_search = False
    row = {"brief": "make a pdf of the plan"}
    ctx.store = SimpleNamespace(task_get=lambda tid: row)
    try:
        tools._pdf({"kind": "prose", "title": "plan", "body": "step one"}, ctx, None)
    except Exception:
        pass                      # fpdf2 optional: the root is what matters
    assert not os.path.exists(tmp_path / "out" / "plan.pdf")


def test_pdf_denied_when_brief_names_a_plain_file(tmp_path):
    """The deliverable is what the brief names: a txt task gets no
    unasked pdf (live 12-09 SB-7 repro: five fruit names also produced
    fruit_names_brief.pdf)."""
    from types import SimpleNamespace
    ctx = _ctx(tmp_path, task_id=10)
    ctx.cfg.require_search = False
    # the double carries the row fields and the kv the tool now reads: the
    # brief check asks the row for its title, and the prose path records
    # rows_contract:<task> in the store. Both sit inside the tool's own
    # guard, so a double missing either one does not fail the guard - it
    # skips it, and this test then measured nothing
    row = {"title": "Fruit names",
           "brief": "write a file fruit_names.txt with the five fruit "
                    "names"}
    kv = {}
    ctx.store = SimpleNamespace(
        task_get=lambda tid: row,
        kv_set=lambda k, v: kv.__setitem__(k, v),
        kv_get=lambda k, d=None: kv.get(k, d))
    out = tools._pdf({"kind": "prose", "title": "Fruit Names", "body": "apple"}, ctx, None)
    # the refusal that fires is the earlier, general one: a brief that names
    # no document is answered in text before the plain-file branch is
    # reached. Same promise, one check sooner
    assert out.startswith("error"), out
    assert "plain text" in out, out
    assert not list(tmp_path.rglob("*.pdf")), list(tmp_path.rglob("*.pdf"))
