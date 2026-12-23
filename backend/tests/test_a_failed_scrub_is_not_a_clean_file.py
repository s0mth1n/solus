"""A scrub that could not be written is not a clean file.

scrub_log_file returned 0 for "nothing needed scrubbing" and for "the write
failed", so a log that still held a card reported as clean - the one shape in
this family with a security edge, because the answer he acts on is the wrong
one.

Driven by making the write fail: the failure is injected at the write of the
temp file, which is where a full disk or a read-only directory would fail.
"""
import builtins
import json
import os

import pytest

from stick import redact


def _log_with_a_card(tmp_path):
    path = tmp_path / "log.jsonl"
    path.write_text(json.dumps({"event": "note",
                                "line": "card 4111 1111 1111 1111 on file"}) + "\n")
    return path


def _fail_the_write(monkeypatch, suffix):
    real_open = builtins.open

    class Dead:
        def __init__(self, fh):
            self.fh = fh

        def write(self, data):
            raise OSError(30, "Read-only file system")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.fh.close()
            return False

    def fake_open(path, mode="r", *a, **k):
        fh = real_open(path, mode, *a, **k)
        if str(path).endswith(suffix) and "w" in mode:
            return Dead(fh)
        return fh

    monkeypatch.setattr(builtins, "open", fake_open)


def test_a_scrub_that_cannot_write_raises_instead_of_reporting_clean(
        tmp_path, monkeypatch):
    path = _log_with_a_card(tmp_path)
    before = path.read_text()
    _fail_the_write(monkeypatch, ".scrub")
    with pytest.raises(redact.ScrubFailed) as caught:
        redact.scrub_log_file(str(path))
    assert "log.jsonl" in str(caught.value)
    # and the file still holds exactly what it held: nothing half-written
    assert path.read_text() == before
    assert not os.path.exists(str(path) + ".scrub")


def test_a_clean_file_still_reports_zero_and_a_scrubbed_one_reports_the_count(
        tmp_path):
    """The other half: 0 still means clean, and a real scrub still counts."""
    clean = tmp_path / "clean.jsonl"
    clean.write_text(json.dumps({"event": "note", "line": "nothing to hide"}) + "\n")
    assert redact.scrub_log_file(str(clean)) == 0
    dirty = _log_with_a_card(tmp_path)
    assert redact.scrub_log_file(str(dirty)) == 1
    assert "4111 1111 1111 1111" not in dirty.read_text()


def test_scrub_logs_reports_a_failure_after_scrubbing_the_other_file(
        tmp_path, monkeypatch):
    """One unwritable log does not stop the other, and the caller still learns."""
    live = _log_with_a_card(tmp_path)
    rot = tmp_path / "log.jsonl.1"
    rot.write_text(json.dumps({"event": "note",
                               "line": "card 4111 1111 1111 1111 rotated"}) + "\n")
    real_open = builtins.open

    class Dead:
        def __init__(self, fh):
            self.fh = fh

        def write(self, data):
            raise OSError(30, "Read-only file system")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.fh.close()
            return False

    def fake_open(path, mode="r", *a, **k):
        fh = real_open(path, mode, *a, **k)
        if str(path).endswith("log.jsonl.scrub") and "w" in mode:
            return Dead(fh)
        return fh

    monkeypatch.setattr(builtins, "open", fake_open)
    with pytest.raises(redact.ScrubFailed):
        redact.scrub_logs(str(tmp_path))
    # the rotation was still scrubbed
    assert "4111 1111 1111 1111" not in rot.read_text()


def test_a_failed_scrub_is_written_down_for_the_boot_notice(tmp_path,
                                                            monkeypatch):
    """The failure reaches the line he reads, not only the trace.

    "The log is ours" is the reasoning that leaves a secret on disk, so a
    scrub that could not run is recorded for the boot notice, carried once,
    and cleared.
    """
    from test_core import make_app
    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    try:
        assert app._scrub_failed_line() == ""      # nothing to say when clean
        app.store.kv_set("log_scrub_failed", "log.jsonl: Read-only file system")
        line = app._scrub_failed_line()
        assert "log.jsonl: Read-only file system" in line, line
        assert "may still hold something it should not" in line, line
        # carried once: a second boot does not repeat it
        assert app._scrub_failed_line() == ""
        assert app.store.kv_get("log_scrub_failed") in ("", None)
    finally:
        srv.stop()


def test_the_boot_notice_carries_the_scrub_failure(tmp_path, monkeypatch):
    """The call site, not just the function.

    A merge deleted `_scrub_failed_line` and left its two call sites behind,
    so every start crashed with AttributeError before the notice went out. The
    function is pinned above; this pins that the line he reads at boot carries
    the sentence, which is what the call site's comment claims.
    """
    import asyncio

    from test_core import make_app, run
    from stick.telegram import NullTG

    class Recording(NullTG):
        def __init__(self):
            super().__init__()
            self.lines = []

        async def send(self, text, reply_to=None, buttons=None):
            self.lines.append(str(text))
            return await super().send(text, reply_to=reply_to, buttons=buttons)

    app, srv = make_app(tmp_path, {"worker": [], "front": []})
    app.tg = tg = Recording()
    app._boot_retry = 0
    monkeypatch.setattr(app.store, "tasks_lost_at_boot",
                        lambda: [{"id": 4, "title": "the report",
                                  "brief": "make the report"}])
    try:
        app.store.kv_set("log_scrub_failed", "log.jsonl: Read-only file system")
        run(asyncio.wait_for(app._boot_recovery(), 30))
        said = "\n".join(tg.lines)
        assert "may still hold something it should not" in said, tg.lines
        assert app.store.kv_get("log_scrub_failed") == ""
    finally:
        srv.stop()
