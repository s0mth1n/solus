"""A file a tool overwrites keeps a way back.

Before this, a worker that rewrote a file left nothing of what was there: the
previous content was gone the moment the write landed, and "put it back" had
nothing to put back.

The reference and path validation is ported from Hermes's
agent/checkpoints/manager.py (_validate_commit_hash, _validate_file_path, MIT);
the cases below are theirs, and the storage is ours.
"""
import os

from stick import checkpoints, codepatch


def test_a_worker_overwriting_a_file_loses_it_without_a_kept_version(tmp_path):
    """The red: the content that was there is gone."""
    path = tmp_path / "notes.txt"
    path.write_text("the freight total is 1000 rupees\n")
    got = codepatch.apply(str(path), "1000", "2000")
    assert got["ok"] is True
    assert "2000" in path.read_text()
    assert "1000" not in path.read_text()      # gone, and nothing kept it


def test_the_previous_version_can_be_put_back(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("the freight total is 1000 rupees\n")
    ref = checkpoints.snapshot(str(tmp_path), str(path), root=str(tmp_path))
    assert ref, "nothing was kept"
    codepatch.apply(str(path), "1000", "2000")
    assert "2000" in path.read_text()
    got = checkpoints.undo(str(tmp_path), ref, "notes.txt", root=str(tmp_path))
    assert got["ok"] is True, got
    assert path.read_text() == "the freight total is 1000 rupees\n"


def test_a_reference_that_is_a_flag_is_refused(tmp_path):
    """Their case: a value starting with '-' would be read as a git flag."""
    for bad in ("-p", "--patch", "", "   ", "not-hex-at-all", "abc"):
        ok, why = checkpoints.validate_ref(bad)
        assert ok is False, (bad, why)
    ok, why = checkpoints.validate_ref("--patch")
    assert "must not start with '-'" in why, why


def test_a_path_that_escapes_the_folder_is_refused(tmp_path):
    """Their case: traversal out of the working directory."""
    for bad in ("../outside.txt", "/etc/passwd", "", "  "):
        ok, why = checkpoints.validate_rel_path(bad, str(tmp_path))
        assert ok is False, (bad, why)
    ok, why = checkpoints.validate_rel_path("../outside.txt", str(tmp_path))
    assert "escapes the working directory" in why, why


def test_undo_refuses_both_before_touching_anything(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("keep me\n")
    ref = checkpoints.snapshot(str(tmp_path), str(path), root=str(tmp_path))
    bad_ref = checkpoints.undo(str(tmp_path), "-p", "notes.txt",
                              root=str(tmp_path))
    bad_path = checkpoints.undo(str(tmp_path), ref, "../escape.txt",
                                root=str(tmp_path))
    assert bad_ref["ok"] is False and "must not start with '-'" in bad_ref["error"]
    assert bad_path["ok"] is False and "escapes" in bad_path["error"]
    assert path.read_text() == "keep me\n"


def test_a_file_that_does_not_exist_yet_has_nothing_to_keep(tmp_path):
    assert checkpoints.snapshot(str(tmp_path), str(tmp_path / "new.txt"),
                                root=str(tmp_path)) == ""


def test_the_kept_versions_of_a_file_are_listed_newest_last(tmp_path):
    path = tmp_path / "notes.txt"
    for text in ("one\n", "two\n", "three\n"):
        path.write_text(text)
        checkpoints.snapshot(str(tmp_path), str(path), root=str(tmp_path))
    got = checkpoints.versions(str(tmp_path), "notes.txt")
    assert len(got) == 3, got
    assert got[-1]["at"] >= got[0]["at"]


def test_an_overwrite_through_the_real_edit_path_keeps_a_way_back(tmp_path):
    """The fix as it is used: the edit path itself keeps the version, so the
    caller does not have to remember to."""
    data = tmp_path / "data"
    data.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    path = work / "notes.txt"
    path.write_text("the freight total is 1000 rupees\n")
    got = codepatch.apply(str(path), "1000", "2000", keep=str(data),
                          root=str(work))
    assert got["ok"] is True and got["kept"], got
    assert "2000" in path.read_text()
    back = checkpoints.undo(str(data), got["kept"], "notes.txt",
                            root=str(work))
    assert back["ok"] is True, back
    assert path.read_text() == "the freight total is 1000 rupees\n"
