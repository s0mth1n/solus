"""The rehearsal's old revision is a ref a fresh clone carries (#490, 12-21).

Both rehearsals install `rehearsal.OLD_REV_REF` first. That used to be a bare
sha, `64f80c7`, and a history rewrite orphaned it: `git cat-file -e` fails and
`git fetch origin 64f80c7` answers "couldn't find remote ref", so the object is
not on the server and no clone made since can install the old build. The two
tests then skipped for two days inside a file that read "1 passed, 1 skipped"
(#490).

A sha cannot survive a rewrite. A tag is cut at a commit and travels with it,
so the pin is the ref; the sha in `OLD_REV_FALLBACK` is only for a checkout
that has the commit and no tag. These tests hold the three things the pin has
to be: reachable from a clone, older than HEAD, and a revision the rehearsal's
own version checks can read.
"""
import os
import subprocess

from stick import rehearsal

#: The tag the repository must carry, as a fact about the repository rather
#: than about the module: written here so a red on a tree that has no
#: `OLD_REV_REF` still says "the ref is not in the repository" instead of
#: raising AttributeError. `test_the_module_names_the_tag_the_repo_carries`
#: holds the two together.
PIN_REF = "rehearsal-old"

REPO = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd)] + list(args),
                          capture_output=True, text=True)


def test_the_pin_resolves_in_a_fresh_clone(tmp_path):
    """Not "it resolves in my working tree": the rehearsals run from a clone,
    and a ref that only exists in one person's checkout is the defect this
    replaces. A clone carries the tags the repository has, so this fails on the
    same box the rehearsal would skip on - which is the point of #490."""
    src, branch, head, dirty = rehearsal._source()
    clone = tmp_path / "clone"
    r = subprocess.run(["git", "clone", "--quiet", src, str(clone)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    # THE GIT QUESTION FIRST, so a red here says what is wrong (the ref is not
    # in the repository) instead of raising an AttributeError from a helper the
    # old tree did not have. Measured on main 5024fa97: this line is the red.
    rev = _git(clone, "rev-parse", "--verify", "--quiet",
               PIN_REF + "^{commit}").stdout.strip()
    assert rev, (f"the ref {PIN_REF} does not resolve in a fresh "
                 f"clone of {src}: both rehearsals skip there, which is #490")
    resolve = getattr(rehearsal, "old_rev", None)
    assert resolve and resolve(str(clone)) == rev, (
        "old_rev() does not resolve the ref this clone carries")
    assert rev != head, (f"the old revision is HEAD ({rev}): there would be "
                        "nothing to upgrade from")
    assert _git(clone, "merge-base", "--is-ancestor", rev, "HEAD").returncode == 0, (
        f"{rev} is not an ancestor of HEAD: a clone of this repo will not "
        "carry it, which is the shallow-clone half of old_rev_needs")


def test_the_module_names_the_tag_the_repo_carries():
    """One name, in two places: the test's and the module's."""
    assert rehearsal.OLD_REV_REF == PIN_REF, (
        f"the module pins {getattr(rehearsal, 'OLD_REV_REF', '<none>')} and "
        f"the repository's tag is {PIN_REF}")


def test_the_pin_carries_what_the_rehearsal_reads(tmp_path):
    """A pin that resolves but predates VERSION and releases.py cannot pass:
    the rehearsal reads the installed build's version with `python -m stick
    --version` and the rollback prints what it went back to. The commit that
    first added deploy/install.sh (ae55dda2, 12-16 09:57) has neither, so it
    resolves and still fails the rehearsal - measured 12-21."""
    src, branch, head, dirty = rehearsal._source()
    rev = rehearsal.old_rev(src)
    assert rev, f"{rehearsal.OLD_REV_REF} does not resolve in {src}"
    # A BUILD FROM BEFORE THE RENAME KEEPS ITS OLD PACKAGE (12-23): the pin is
    # the old side of an upgrade, and an old box has backend/solus/, which is
    # exactly what the upgrade rehearsal installs with that build's own
    # installer and then moves (rehearsal.predates_the_move). Asking it for
    # backend/stick/releases.py asked an old build to have the new name.
    pkg = "solus" if rehearsal.predates_the_move(src, rev) else "stick"
    for path in ("VERSION", f"backend/{pkg}/releases.py",
                 "deploy/install.sh"):
        assert _git(src, "cat-file", "-e", f"{rev}:{path}").returncode == 0, (
            f"the pinned revision {rev} has no {path}: the rehearsal's version"
            " checks would fail on it")


def test_the_ref_and_the_fallback_name_the_same_commit(tmp_path):
    """The fallback is not a second opinion, it is the same commit for a box
    that did not get the tag. If the tag is ever moved, this says so instead of
    the two quietly disagreeing about what the old build is."""
    src, branch, head, dirty = rehearsal._source()
    tag = _git(src, "rev-parse", "--verify", "--quiet",
               rehearsal.OLD_REV_REF + "^{commit}").stdout.strip()
    fallback = _git(src, "rev-parse", "--verify", "--quiet",
                    rehearsal.OLD_REV_FALLBACK + "^{commit}").stdout.strip()
    assert tag, f"{rehearsal.OLD_REV_REF} does not resolve in {src}"
    assert fallback, (f"OLD_REV_FALLBACK ({rehearsal.OLD_REV_FALLBACK}) is not "
                      f"an object in {src}: a fallback that does not resolve "
                      "is a second name for the same defect")
    assert tag == fallback, (
        f"{rehearsal.OLD_REV_REF} is {tag} and OLD_REV_FALLBACK is {fallback}: "
        "the tag moved and the constant did not, so the two halves of the pin "
        "disagree about which build the old side is")
