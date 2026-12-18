"""A guard that raises and then permits is a guard that fails open.

The gate found this in _scratch_guard (12-16): the second comparison used the
raw path rather than its abspath, so a relative path raised ValueError and the
guard returned the "allowed" answer. The fact that another guard also covers
the chokepoint is luck, not design.

Two things are pinned here: a relative path is judged on its real location,
and an input the comparison cannot handle is DENIED rather than allowed - fed
as real input, not by mocking the comparison to raise.
"""
from types import SimpleNamespace

from solus import tools


class _Ctx:
    """A worker context: a scratch folder per task, out/ above it."""

    def __init__(self, root, task_id=2, worker=True):
        self.cfg = SimpleNamespace(data_dir=str(root), shell_timeout=20)
        self.task_id = task_id
        self.is_worker = worker

    def data_path(self, *p):
        import os
        return os.path.join(self.cfg.data_dir, *p)


def test_a_relative_path_that_names_another_workers_scratch_is_denied(tmp_path):
    """The escaping input the gate found: relative, so the old comparison
    raised and the guard said allowed."""
    ctx = _Ctx(tmp_path)
    for path in ("out/w1/secret.txt", "./out/w1/secret.txt",
                 "out/../out/w1/secret.txt"):
        deny = tools._scratch_guard(ctx, path)
        assert deny and "another worker" in deny, (path, deny)


def test_this_workers_own_scratch_and_the_shared_out_are_allowed(tmp_path):
    ctx = _Ctx(tmp_path)
    assert tools._scratch_guard(ctx, str(tmp_path / "out/w2/mine.txt")) is None
    assert tools._scratch_guard(ctx, str(tmp_path / "out/shared.txt")) is None


def test_an_input_the_comparison_cannot_handle_is_denied_not_allowed(
        tmp_path):
    """Real input, not a mocked raise: bytes mixed with str makes commonpath
    raise TypeError. The guard must deny, and say why."""
    ctx = _Ctx(tmp_path)
    deny = tools._scratch_guard(ctx, b"out/w1/secret.txt")
    assert deny is not None, "a path the guard cannot judge was allowed"
    assert "can't check" in deny, deny


def test_the_private_guard_fails_closed_too(tmp_path):
    ctx = _Ctx(tmp_path)
    # inside the app's own data folder, in a form the comparison cannot judge
    deny = tools._private_guard(ctx, b"app_token")
    assert deny is not None, "the private guard allowed a path it could not judge"
    assert "can't check" in deny, deny
    # and the ordinary case still denies, and the allowed folders still allow
    # THE RULE NAMES THE PRIVATE FILES, NOT THE FOLDER (12-18). This used to
    # assert that any file at the data root was refused, which refused the
    # owner's own list.txt too - a worker told "that path is the app's" never
    # read the file it was asked for and reported a verification it had not
    # done. What is private is named by solus/deny.py, so the assertion uses a
    # name that is on that list and one that is not.
    assert tools._private_guard(ctx, str(tmp_path / "secrets.json")), \
        "the app's secrets store was readable by a worker"
    assert tools._private_guard(ctx, str(tmp_path / "list.txt")) is None, \
        "a plain file in the data folder was refused as if it were private"
    assert tools._private_guard(ctx, str(tmp_path / "out/w2/mine.txt")) is None


def test_the_reroot_does_not_raise_on_a_relative_path(tmp_path):
    """_write_root had the same shape: a relative path raised and fell through
    un-rerooted, which is how a bare name landed in the data root (SB-7)."""
    ctx = _Ctx(tmp_path)
    got = tools._write_root(ctx, "out/fruit_names.txt")
    assert got.startswith(str(tmp_path / "out/w2")), got
    assert tools._write_root(ctx, b"out/x.txt") == b"out/x.txt"


def test_write_file_denies_before_the_reroot_ever_runs(tmp_path, monkeypatch):
    """_write_root returns the path unchanged when it cannot resolve it, so the
    guarantee that an unjudgeable path is never written lives in the ORDER of
    two calls: _scratch_guard first, _write_root after. That is one refactor
    from gone, so it is pinned here."""
    ctx = _Ctx(tmp_path)
    reached = []
    monkeypatch.setattr(tools, "_write_root",
                        lambda c, p: reached.append(p) or p)
    deny = tools._write_file({"path": "out/w1/photo.jpg", "content": "x"},
                             ctx, None)
    assert isinstance(deny, str) and "another worker" in deny, deny
    assert reached == [], "the reroot ran on a path the guard had denied"


def test_the_guard_order_is_what_protects_it_not_luck(tmp_path, monkeypatch):
    """A source-order assertion, deliberately: if someone moves the reroot
    above the guard, the test above still passes only by accident of the
    reroot's own fallthrough, and this one fails."""
    import inspect
    src = inspect.getsource(tools._write_file)
    guard = src.index("_scratch_guard(ctx, path)")
    reroot = src.index("_write_root(ctx, path)")
    assert guard < reroot, "the reroot now runs before the guard"


def test_ordinary_worker_paths_are_still_allowed(tmp_path):
    """What stops a future reader from 'fixing' this by denying every relative
    path: the normal cases still pass."""
    ctx = _Ctx(tmp_path)
    assert tools._scratch_guard(ctx, "out/w2/mine.txt") is None
    assert tools._scratch_guard(ctx, "out/shared.txt") is None
    assert tools._scratch_guard(ctx, str(tmp_path / "out/w2/mine.txt")) is None
    assert tools._write_root(ctx, str(tmp_path / "out/w2/mine.txt")) == \
        str(tmp_path / "out/w2/mine.txt")


def test_denied_when_unjudgeable_against_the_scratch_derived_root(tmp_path):
    """Two different questions, and combining them wrongly is how the relative
    spelling would have slipped through: the root the path is JUDGED against is
    the scratch's parent (it moved under the workspace), while a relative path
    is RESOLVED from the data root, which is what every caller does. Denial for
    an unjudgeable path has to hold against the scratch-derived root."""
    ctx = _Ctx(tmp_path)
    assert tools._scratch_guard(ctx, b"out/w1/x") is not None
    assert tools._scratch_guard(ctx, None) is not None
    # and a path outside the scratch root is not this guard's business: it is
    # not another worker's scratch, so it is not denied here
    assert tools._scratch_guard(ctx, str(tmp_path / "out" / "report.txt")) is None
    assert tools._scratch_guard(ctx, str(tmp_path / "elsewhere" / "x.txt")) is None
