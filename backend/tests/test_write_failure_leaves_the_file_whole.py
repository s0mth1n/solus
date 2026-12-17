"""A write that fails part-way must leave his file as it was.

Measured before the fix, on the path an edit to a delivered file takes: a
write that hit "No space left on device" after 55 bytes left 55 bytes of the
new text on disk, the original 56 bytes gone, and the reply said "so
critique.md was not changed" - data loss and a false sentence in one breath.

The failure is injected rather than made by filling a disk: `open` for the
write returns a handle that writes half the data and then raises ENOSPC. That
is the same fault the disk would produce, at the same point, without needing a
full filesystem to reproduce it.
"""
import builtins

from test_core import make_app

ORIGINAL = "# Critique\n\n## Pricing\n- tiers muddled\n\n## Tone\n- harsh\n"
EDITED = ("# Critique (revised)\n\n## Pricing\n- tiers muddled\n"
          "- annual minimum unclear\n\n## Tone\n- harsh\n- add a date field\n")


def _setup(tmp_path):
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    target = tmp_path / "out" / "w1" / "critique.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(ORIGINAL)
    src = tmp_path / "scratch" / "critique.md"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(EDITED)
    tid = app.store.task_create("Critique edit",
                                "change it\n\nReplaces: " + str(target))
    return app, srv, target, src, tid


def _fail_halfway(monkeypatch, prefix="critique.md"):
    real_open = builtins.open

    class Half:
        def __init__(self, fh):
            self.fh = fh

        def write(self, data):
            self.fh.write(data[:len(data) // 2])
            raise OSError(28, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.fh.close()
            return False

    def fake_open(path, mode="r", *a, **k):
        fh = real_open(path, mode, *a, **k)
        # ANY write to that file, whether it goes straight at it or beside
        # it: the test pins the outcome, not the mechanism
        if str(path).rsplit("/", 1)[-1].startswith(prefix) \
                and "w" in mode:
            return Half(fh)
        return fh

    monkeypatch.setattr(builtins, "open", fake_open)


def test_a_write_that_fails_halfway_leaves_the_old_file_whole(tmp_path,
                                                              monkeypatch):
    app, srv, target, src, tid = _setup(tmp_path)
    try:
        _fail_halfway(monkeypatch)
        res = app._apply_replacement(
            tid, {"task_id": tid, "ok": True, "text": "Changed.",
                  "files": [str(src)]})
        assert res.get("ok") is False, res
        assert "No space left on device" in str(res.get("text")), res
        # the file he had is exactly as it was, byte for byte
        assert target.read_text() == ORIGINAL, target.read_text()
        # and nothing half-written is left beside it
        assert [p.name for p in target.parent.iterdir()] == ["critique.md"], \
            [p.name for p in target.parent.iterdir()]
    finally:
        srv.stop()


def test_a_write_that_lands_replaces_the_file_whole(tmp_path):
    """The other half: a write that works leaves the new file, no leftovers."""
    app, srv, target, src, tid = _setup(tmp_path)
    try:
        res = app._apply_replacement(
            tid, {"task_id": tid, "ok": True, "text": "Changed.",
                  "files": [str(src)]})
        assert res.get("ok") is not False, res
        assert target.read_text() == EDITED
        assert [p.name for p in target.parent.iterdir()] == ["critique.md"], \
            [p.name for p in target.parent.iterdir()]
    finally:
        srv.stop()


def test_a_strip_that_cannot_write_withholds_the_file_and_says_so(tmp_path,
                                                                monkeypatch):
    """The contact strip on a delivered file: atomic, and never silent.

    `_ground_deliverable` rewrites his delivered file to take out details the
    run could not back. It used to do that with `open(path, "w")` and swallow
    the error: a failure part way truncated a file he already had and nothing
    was said. Now the write is atomic, and a strip that cannot run means the
    file is not sent.
    """
    from solus import agent as A
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    try:
        path = tmp_path / "out" / "w1" / "summary.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Summary\nCall me on 020 7946 0958.\n")
        before = path.read_text()
        monkeypatch.setattr(A, "_cut_unbacked_contacts",
                            lambda text, led, live: (before, 1), raising=False)
        _fail_halfway(monkeypatch, "summary.md")
        ok = app._ground_deliverable(str(path), 1)
        assert ok is False
        assert path.read_text() == before        # his file, byte for byte
        assert [p.name for p in path.parent.iterdir()] == ["summary.md"]
    finally:
        srv.stop()


def test_two_writes_to_one_file_do_not_share_a_temp(tmp_path, monkeypatch):
    """Two concurrent writes must not see each other's temp file.

    The temp name used to be `target + ".solus-tmp"`, so two writes of the
    same delivered file collided on it: one write's cleanup deleted the
    other's temp. The name is unique per write now.
    """
    import threading
    from solus.atomicwrite import atomic_write_bytes

    target = tmp_path / "shared.md"
    target.write_text("start")
    seen = []
    real_replace = __import__("os").replace

    def slow_replace(src, dst):
        seen.append(src)
        return real_replace(src, dst)

    monkeypatch.setattr("os.replace", slow_replace)
    threads = [threading.Thread(target=atomic_write_bytes,
                                args=(str(target), f"body-{i}".encode()))
               for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(seen) == 2
    assert seen[0] != seen[1], seen
    assert target.read_text() in ("body-0", "body-1")
