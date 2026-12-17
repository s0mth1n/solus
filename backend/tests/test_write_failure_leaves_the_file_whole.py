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


def _fail_halfway(monkeypatch):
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
        if str(path).rsplit("/", 1)[-1].startswith("critique.md") \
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
