"""A generated line that names a commit names one this tree contains.

THE DEFECT THIS FILE IS FOR (12-20). Two lines in docs/ are written by a
script and stamp themselves with the commit they describe: the board's
completion sentence ("completion count at `<sha>`") and the audit's header
("Computed at `<sha>`"). On main both named a commit the repository does not
have - the trees they were computed at were replaced by the fifth rebuild -
and both still read as provenance: recompute at that commit and the figures
must match. Nobody could, and no check said so. The completion sentence's
check compared the figures at the commit it named, which it did well, and the
audit header was checked for a forty-character hex shape, which a made-up sha
satisfies.

So the two halves are tested here, and they are the two halves the issue asks
for: the generator refuses to write a stamp it cannot back, and the gate
refuses a line that names a commit this tree does not contain or does not
descend from. The last test is the defect itself: generate the line, rewrite
the commit under it the way a rebase does, and the line is caught.
"""
import os
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
_SCRIPTS = os.path.join(_BACKEND, "scripts")
for _p in (_BACKEND, _SCRIPTS):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import docs_truth as DT  # noqa: E402
import score_audit as A  # noqa: E402
import stamps as ST  # noqa: E402

REPO = ST.REPO


def _doc(tmp_path, body, name="DOC.md"):
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return str(p)


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=True).stdout.strip()


def _a_repo_with_the_board(tmp_path):
    """A repository whose docs/COMPARISON.md is the real board, committed.

    The generator's refusals are about the tree it is standing in, so they are
    tested in a tree of their own rather than by dirtying this one."""
    repo = tmp_path / "tree"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "COMPARISON.md").write_text(
        open(A.DOC, encoding="utf-8").read(), encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "docs/COMPARISON.md")
    _git(repo, "commit", "-qm", "the board")
    return repo


def _stamp_results(results):
    return [r for r in results if r["claim"].startswith("stamp:")]


def test_a_stamp_naming_a_commit_this_tree_does_not_have_fails(tmp_path):
    """The completion sentence's own shape, naming a commit that is gone.

    c22426aad is the sha main's line actually carried. The gate has to say so,
    name the doc, and say what to run instead - a red nobody can act on is the
    same as no red."""
    doc = _doc(tmp_path, "a line (completion count at `c22426aad`, generated "
                         "by scripts/score_audit.py --completion)\n")
    got = _stamp_results(list(DT.check([doc])))
    assert len(got) == 1, got
    assert got[0]["status"] == "failed", got[0]
    assert got[0]["doc"] == doc
    assert "c22426aad" in got[0]["detail"]
    assert "does not contain" in got[0]["detail"]
    assert "--completion" in got[0]["detail"], (
        "the failure has to say how to fix it, or it is a red nobody can act "
        "on: " + got[0]["detail"])


def test_a_stamp_naming_a_commit_this_tree_has_passes(tmp_path):
    """The same shape naming the commit this tree is at, which is what the
    generator writes, is not a red."""
    sha = ST.head()
    assert sha, "this checkout has no HEAD, so nothing here can be tested"
    doc = _doc(tmp_path, "a line (completion count at `%s`, generated)\n"
               % sha[:7])
    assert _stamp_results(list(DT.check([doc]))) == []


def test_a_stamp_naming_a_commit_off_this_branch_fails(tmp_path):
    """Existing is not enough: #69's second case was a commit that is real but
    lives on another branch, and the figures at it describe a tree this branch
    does not descend from."""
    repo = tmp_path / "side"
    repo.mkdir()
    (repo / "a").write_text("1", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "a")
    _git(repo, "commit", "-qm", "the trunk")
    _git(repo, "checkout", "-qb", "side")
    (repo / "b").write_text("2", encoding="utf-8")
    _git(repo, "add", "b")
    _git(repo, "commit", "-qm", "the side work")
    off = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    got = ST.problems("completion count at `%s`" % off[:7], repo=str(repo))
    assert len(got) == 1, got
    assert got[0]["status"] == "failed"
    assert "not an ancestor" in got[0]["detail"], got[0]["detail"]


def test_a_rewrite_that_orphans_the_stamp_is_caught(tmp_path):
    """THE DEFECT ITSELF. The generator writes the line at the head it is
    committed at; then the branch is replayed onto a newer base, which is what
    a rebase does. The line is unchanged, the figures are unchanged, and it now
    names a commit this branch does not descend from - #69's second case.
    Before this check that was silent; here it is a red."""
    repo = tmp_path / "tree"
    (repo / "docs").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("the first commit\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "the first commit")
    doc = repo / "docs" / "COMPARISON.md"
    doc.write_text(open(A.DOC, encoding="utf-8").read(), encoding="utf-8")
    _git(repo, "add", "docs/COMPARISON.md")
    _git(repo, "commit", "-qm", "the board")
    rc, said = A.write_completion(repo=str(repo), doc=str(doc))
    assert rc == 0, said
    _git(repo, "commit", "-qam", "the sentence")
    assert ST.problems(doc.read_text(encoding="utf-8"),
                       repo=str(repo)) == [], (
        "the generator wrote a line its own tree cannot back")
    # the base moves on, and the branch is replayed onto it: the two commits
    # the sentence was computed on are rewritten, which is a rebase
    _git(repo, "checkout", "-qb", "base", "HEAD~2")
    (repo / "other.txt").write_text("other work\n", encoding="utf-8")
    _git(repo, "add", "other.txt")
    _git(repo, "commit", "-qm", "the other work")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "rebase", "-q", "base")
    got = ST.problems(doc.read_text(encoding="utf-8"), repo=str(repo))
    assert len(got) == 1, got
    assert got[0]["status"] == "failed"
    assert got[0]["name"] == "completion sentence"
    assert "not an ancestor" in got[0]["detail"], got[0]["detail"]


def test_a_shallow_clone_says_it_cannot_tell_rather_than_passing():
    """A clone cut short carries HEAD and not the history behind it, so a
    commit it does not have may be a real ancestor. That is "could not look",
    which is not a pass (#123) - the run prints it and the reader knows the
    check was not answered."""
    real = ST.shallow
    ST.shallow = lambda repo=None: True
    try:
        got = ST.problems("Computed at `deadbeefdeadbeefdeadbeef`")
    finally:
        ST.shallow = real
    assert len(got) == 1, got
    assert got[0]["status"] == "unchecked", got[0]
    assert "shallow" in got[0]["detail"]


def test_the_generator_refuses_a_table_that_is_not_the_table_at_the_head(
        tmp_path):
    """Counting a working tree that differs from HEAD stamps a commit whose
    table does not have these figures yet - the shape that made the line
    wrong in the first place. The answer is to commit the table and run it at
    the head that will merge, and the generator says exactly that."""
    repo = _a_repo_with_the_board(tmp_path)
    doc = repo / "docs" / "COMPARISON.md"
    text = doc.read_text(encoding="utf-8")
    doc.write_text(text.replace("118 of the 122 rows", "117 of the 122 rows", 1),
                   encoding="utf-8")
    rc, said = A.write_completion(repo=str(repo), doc=str(doc))
    assert rc == 2, said
    assert "not the table at" in said, said
    assert "Commit the table first" in said, said
    # refused means untouched, not half-written
    assert "117 of the 122" in doc.read_text(encoding="utf-8")


def test_the_generator_refuses_when_git_cannot_say_which_commit(tmp_path):
    """No HEAD means no commit to name. The old code wrote an empty stamp -
    "completion count at ``" - which is a generated line naming nothing and
    reads as a line naming something."""
    repo = _a_repo_with_the_board(tmp_path)
    real = A.head
    A.head = lambda short=True, repo=None: ""
    try:
        rc, said = A.write_completion(repo=str(repo),
                                      doc=str(repo / "docs" / "COMPARISON.md"))
    finally:
        A.head = real
    assert rc == 2, said
    assert "no commit to name" in said, said


def test_the_audit_writer_refuses_a_stamp_the_tree_cannot_back(tmp_path):
    """The audit's header is the second line of this shape. Its figures come
    from a long pass, but its stamp is written by the same run, and the writer
    refuses one that names a commit the tree does not have rather than writing
    a header nobody can check."""
    text = open(A.DOC, encoding="utf-8").read()
    rows = A.rows_of(text)
    aud = {r[0]: {"state": "unverified", "missing": []} for r in rows}
    pub = A.compute(rows, aud, downgrade=False)
    out = {"published": pub, "audited": pub, "moved": [], "unverified": [],
           "doubts": []}
    lines = {c[0]: ln for ln in text.splitlines() for c in [A.cells(ln)]
             if len(c) == A.COLS and c[0].isdigit()}
    path = tmp_path / "SCORE-AUDIT.md"
    real = A._git_head
    A._git_head = lambda: "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    try:
        problems = A.write_markdown(str(path), out, rows, lines)
    finally:
        A._git_head = real
    assert problems, "the writer accepted a stamp naming a commit it lacks"
    assert "deadbeef" in problems[0], problems
    assert not path.exists(), "the document was written despite the refusal"


def test_the_real_docs_carry_no_stamp_the_tree_cannot_back():
    """The two generated lines in this tree, checked where they live. This is
    the assertion that fails on main before the sentence is regenerated."""
    for doc in ("docs/COMPARISON.md", "docs/SCORE-AUDIT.md"):
        text = open(os.path.join(REPO, doc), encoding="utf-8").read()
        got = ST.problems(text)
        assert got == [], (
            "%s: %s" % (doc, "; ".join(g["detail"] for g in got)))
