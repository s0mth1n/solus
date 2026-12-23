"""A sentence may name only the cause the code established.

Found by sweeping the user-facing sentences that explain WHY (main 12-17): the
same shape as the restart line that read an absent note as "not a crash", and
the refusal sentence that named a cause the state never established. Four
sentences, each of which named a cause it had not checked.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stick import health  # noqa: E402
from stick.agent import _fetch_failed_line  # noqa: E402


# ---- 1. a failed photo fetch ------------------------------------------

def test_a_failed_fetch_carries_the_error_it_has():
    line = _fetch_failed_line(OSError(2, "No such file or directory"),
                              "that photo", "Send it again.")
    assert "No such file or directory" in line, line
    assert "the download failed" not in line, line


def test_a_failed_fetch_with_nothing_to_say_does_not_pick_a_cause():
    line = _fetch_failed_line(Exception(), "that photo", "Send it again.")
    assert "could not tell why" in line, line
    assert "download" not in line, line


# ---- 2. the health probe's four states --------------------------------

def test_a_missing_data_folder_says_that_and_not_never_started(tmp_path):
    got = health._store(str(tmp_path / "nope"))
    assert got["ok"] is False
    assert "data folder is not there" in got["error"], got
    assert "never started" not in got["error"], got


def test_a_folder_with_no_database_says_that(tmp_path):
    got = health._store(str(tmp_path))
    assert got["ok"] is False
    assert "holds no database file yet" in got["error"], got
    assert "never started" not in got["error"], got


def test_a_database_this_user_cannot_read_says_that(tmp_path):
    path = tmp_path / "solus.db"
    path.write_bytes(b"")
    os.chmod(path, 0o000)
    try:
        got = health._store(str(tmp_path))
        assert got["ok"] is False, got
        assert "cannot read it" in got["error"], got
    finally:
        os.chmod(path, 0o600)


def test_the_four_states_are_four_different_sentences(tmp_path):
    """The point of the split: one sentence for four states told us nothing
    when we read it while chasing the wedge."""
    seen = set()
    seen.add(health._store(str(tmp_path / "nope"))["error"])
    seen.add(health._store(str(tmp_path))["error"])
    path = tmp_path / "solus.db"
    path.write_bytes(b"")
    os.chmod(path, 0o000)
    try:
        seen.add(health._store(str(tmp_path))["error"])
    finally:
        os.chmod(path, 0o600)
    assert len(seen) == 3, seen


# ---- 3. a setting whose line is not in the file -----------------------

def test_a_missing_setting_line_says_the_file_was_read(tmp_path):
    from stick import settings
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        path = tmp_path / "config.yaml"
        # a file that was read and has no allowlist line in it
        path.write_text("shell: false\n", encoding="utf-8")
        app.cfg._loaded_from = str(path)
        out = settings.apply(app.cfg, app.store, "allowlist", "12345")
    finally:
        srv.stop()
    assert out["ok"] is False, out
    err = out["error"]
    assert "could not find that key" not in err, err
    assert "read the config file" in err, err


def test_an_unreadable_config_says_so_instead_of_no_file(tmp_path):
    from stick import settings
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    path = tmp_path / "config.yaml"
    path.write_text("shell: false\n", encoding="utf-8")
    app.cfg._loaded_from = str(path)
    os.chmod(path, 0o000)
    try:
        out = settings.apply(app.cfg, app.store, "allowlist", "12345")
        assert out["ok"] is False, out
        assert "would not open" in out["error"], out["error"]
        assert "no config file" not in out["error"], out["error"]
    finally:
        os.chmod(path, 0o600)
        srv.stop()


# ---- 1b. a timeout names itself ---------------------------------------

def test_a_timeout_says_it_timed_out():
    """asyncio.TimeoutError has an empty str, so the helper would have said "I
    could not tell why". Honest, but the class establishes the cause (gate 6)."""
    import asyncio
    line = _fetch_failed_line(asyncio.TimeoutError(), "that photo",
                              "Send it again.")
    assert "timed out" in line, line
    assert "could not tell why" not in line, line


# ---- 4. a save that fails ---------------------------------------------

def test_a_failed_save_carries_the_error(tmp_path):
    """agent.py:8169 swallowed the OSError: a full disk, a read-only mount and a
    permissions fault all read as "I couldn't save the change", and the trace
    carried only the handler name. This was the one of the four with no test
    behind it (gate 6)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from test_core import make_app
    from stick import atomicwrite

    app, _srv = make_app(tmp_path, [])
    target = tmp_path / "report.pdf"
    target.write_bytes(b"old")
    app.store.task_get = lambda tid: {"brief": "Replaces: %s" % target}
    # THE FAILURE IS PUT WHERE THE WRITE NOW HAPPENS (12-18). This used to
    # patch builtins.open to raise on a write to the target, which stopped
    # reaching the code the moment the replace became atomic: the write goes
    # to a temp file beside the target and is renamed, so the patched open was
    # never called, no OSError was raised, and the sentence he got was
    # "Nothing in report.pdf actually changed" - a reason that was not the
    # reason. The disk-full case is what this names, so it is raised from the
    # one call that does the writing.
    real = atomicwrite.atomic_write_bytes

    def fake(path, data):
        if str(path) == str(target):
            raise OSError(28, "No space left on device")
        return real(path, data)

    atomicwrite.atomic_write_bytes = fake
    try:
        out = app._apply_replacement(1, {"ok": True, "files": [str(target)]})
    finally:
        atomicwrite.atomic_write_bytes = real
    assert out["ok"] is False, out
    assert "No space left on device" in out["text"], out["text"]
