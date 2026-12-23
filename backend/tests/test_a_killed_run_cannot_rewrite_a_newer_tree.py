"""A killed run's leftovers may not rewrite a tree that has moved on.

Measured 12-19 by the sweep lane: canfail's journal held only a path and the
original bytes, and it survives a SIGKILL by design. A run killed at one commit
left a journal behind; the tree then moved to another commit; and the next
run's recovery wrote the old bytes back over the new file. A file was
byte-identical to a head two commits old for most of a 4076-test run, and all
34 of that run's failures described neither commit.

The instrument every other number rests on had quietly become able to measure
the wrong tree, so the journal now carries the commit it was taken at and a
hash of both versions, and recovery restores only when the commit is the same
and the bytes on disk are the mutation that journal wrote. Anything else is
refused, named, and left alone.

Two directions, because the fix is only right if it keeps working when nothing
moved: a journal from another commit is refused and the file is untouched, and
a journal from this commit still restores.
"""
import hashlib
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import canfail  # noqa: E402


@pytest.fixture(autouse=True)
def _own_journal(tmp_path, monkeypatch):
    """Each test reads and writes a journal of its own. The real one is shared
    by the whole tree, and under parallel workers another test's live can-fail
    mutation of stick/agent.py sat in it: recover_journal() here then
    "restored" agent.py under that test (main CI 12-23, restored ==
    ['.../stick/agent.py'] where [] was expected)."""
    d = tmp_path / "journal"
    monkeypatch.setattr(canfail, "_journal_dir", lambda: str(d))


def _entry(path, src, mutated, commit):
    """Write a journal entry the way a killed run would have left one."""
    d = canfail._journal_dir()
    os.makedirs(d, exist_ok=True)
    name = hashlib.sha1(os.path.abspath(str(path)).encode("utf-8")).hexdigest()
    full = os.path.join(d, name + ".json")
    with open(full, "w", encoding="utf-8") as f:
        json.dump({"path": os.path.abspath(str(path)), "src": src,
                   "commit": commit, "src_sha": canfail._sha(src),
                   "mut_sha": canfail._sha(mutated)}, f)
    return full


def _clean(full):
    for p in (full, full[:-5] + ".refused"):
        try:
            os.unlink(p)
        except OSError:
            pass


def test_a_journal_from_another_commit_is_refused_and_the_file_is_untouched(
        tmp_path, capsys):
    target = tmp_path / "mod.py"
    target.write_text("the newer tree\n")
    journal = _entry(target, "the older tree\n", "the mutation\n", "0" * 40)
    try:
        restored = canfail.recover_journal()
        err = capsys.readouterr().err
        assert target.read_text() == "the newer tree\n", (
            "a journal from another commit rewrote a newer file")
        assert restored == [], restored
        assert "different commit" in err, err
        assert "REFUSED" in err, err
        assert not os.path.exists(journal), "the refused entry was retried"
        assert os.path.exists(journal[:-5] + ".refused"), (
            "the evidence that a run died here was thrown away")
    finally:
        _clean(journal)


def test_a_journal_from_this_commit_still_restores(tmp_path, capsys):
    target = tmp_path / "mod.py"
    target.write_text("the mutation\n")
    journal = _entry(target, "the original\n", "the mutation\n",
                     canfail._head())
    try:
        restored = canfail.recover_journal()
        assert restored == [str(target)], restored
        assert target.read_text() == "the original\n", (
            "the recovery stopped working when nothing had moved")
        assert "A PREVIOUS RUN WAS KILLED" in capsys.readouterr().err
        assert not os.path.exists(journal), "the applied entry was left behind"
    finally:
        _clean(journal)


def test_a_journal_that_cannot_name_its_commit_is_refused(tmp_path, capsys):
    """No commit in the entry means nobody can say these bytes belong to this
    tree, and a guess here is what put a two-commit-old file into a sweep."""
    target = tmp_path / "mod.py"
    target.write_text("the newer tree\n")
    journal = _entry(target, "the older tree\n", "the mutation\n", "")
    try:
        assert canfail.recover_journal() == []
        assert target.read_text() == "the newer tree\n"
        assert "cannot identify the commit" in capsys.readouterr().err
    finally:
        _clean(journal)


def test_a_file_someone_else_edited_since_is_not_overwritten(tmp_path, capsys):
    """The same commit, but the bytes on disk are neither the mutation nor the
    original: an editor has been here, and restoring would undo their work."""
    target = tmp_path / "mod.py"
    target.write_text("edited by somebody else\n")
    journal = _entry(target, "the original\n", "the mutation\n",
                     canfail._head())
    try:
        assert canfail.recover_journal() == []
        assert target.read_text() == "edited by somebody else\n"
        assert "not the mutation" in capsys.readouterr().err
    finally:
        _clean(journal)
