"""An install run from a detached checkout installs the commit it is on.

main 12-17: a gated tree is a detached merge commit, and a rollback leaves one
behind, so the shape that most needs to install was the shape that could not.
`rev-parse --abbrev-ref HEAD` answers the literal word HEAD in a detached
worktree; HEAD is not lowercase hex, so REF_SHA stayed empty; the fresh-clone
path then ran `git clone --branch HEAD` and died with "Remote branch HEAD not
found" and exit 128, before the venv existed.

Every case here runs the real deploy/install.sh as a subprocess against a
throwaway repo, the way test_install_vps_defects.py does, with one difference:
the script is started from a checkout whose HEAD is detached, which is a state
no other install test puts it in. STICK_BRANCH is removed from the environment
in all of them, because the ref is what the script is supposed to work out for
itself here.

What each case would catch:

    test_an_install_from_a_detached_checkout_installs_that_commit
        the defect itself: HEAD reaching the clone as a branch name
    test_a_checkout_on_a_branch_still_installs_that_branch
        the fix firing where there was no problem, and installing a sha
        nobody asked for
    test_a_tree_that_is_not_a_checkout_still_installs_main
        the fallback chain ending somewhere that is not a ref at all
"""
import shutil
import subprocess

from install_vps_support import *  # noqa: F401,F403


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, check=True
                          ).stdout.strip()


def _checkout(tmp_path, detach=True):
    """The fixture repo, carrying this repo's own deploy/install.sh, mirrored
    to a bare 'remote', with the checkout HEAD detached or left on main."""
    src = _repo(tmp_path)
    (src / "deploy" / "install.sh").write_text(
        open(SCRIPT, encoding="utf-8").read(), encoding="utf-8")
    subprocess.run(["git", "-C", str(src), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(src), "-c", "user.email=a@b",
                    "-c", "user.name=a", "commit", "-qm", "two"], check=True)
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)],
                   check=True)
    sha = _git(src, "rev-parse", "HEAD")
    if detach:
        subprocess.run(["git", "-C", str(src), "checkout", "-q", "--detach"],
                       check=True)
    return src, bare, sha


def _install(tmp_path, src, repo):
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    _shim(bin_dir, "systemctl", "#!/bin/sh\nexit 0\n")
    _shim(bin_dir, "runuser", '#!/bin/sh\nshift 2\nexec "$@"\n')
    env = _env(tmp_path, repo, bin_dir)
    # nothing names the ref: the script has to read it off the checkout it is
    # running in, which is the whole subject of this file
    env.pop("STICK_BRANCH", None)
    return subprocess.run(["bash", str(src / "deploy" / "install.sh")],
                          env=env, capture_output=True, text=True,
                          timeout=300)


def test_an_install_from_a_detached_checkout_installs_that_commit(tmp_path):
    src, repo, sha = _checkout(tmp_path)
    # the state the defect needed, asserted rather than assumed
    assert _git(src, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"

    r = _install(tmp_path, src, repo)
    out = r.stdout + r.stderr
    assert "Remote branch HEAD not found" not in out, out
    assert r.returncode == 0, out
    assert "install: test run finished" in out, out

    prefix = tmp_path / "root" / "opt" / "solus"
    # it got past the clone and built the venv, which is what the 128 stopped
    assert (prefix / "venv" / "bin" / "python").exists(), out
    assert (prefix / "backend" / "requirements.txt").exists(), out

    # and what is on the box is the commit the checkout was detached at, not a
    # branch tip that happened to be nearby
    assert _git(prefix, "rev-parse", "HEAD") == sha, out
    assert _git(prefix, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD", out
    # it says which commit it installed
    assert sha in out, out


def test_a_checkout_on_a_branch_installs_that_branch_pinned_to_its_commit(tmp_path):
    """A branch deploy lands DETACHED at the commit that branch was at (12-19).

    THIS TEST USED TO ASSERT THE OPPOSITE, and the change is in the guarantee
    rather than in the implementation: it asserted `--abbrev-ref HEAD` was
    "main" on the box, because when it was written the script's only promise
    was "whatever the branch is at fetch time". At that time "on main" was the
    truthful description. It stopped being truthful when the install began
    resolving the branch to a commit once and verifying the box against it:
    "on main" is a claim that goes false the moment main moves, and it is the
    claim that produced two tree mismatches on the box tonight - the deploy said
    it was on a branch and was in fact on a commit that branch had left.

    So what this pins is the guarantee: the box ends up on the commit that was
    resolved, detached, and the pin is what it is verified against. It fails if
    the pin ever stops pinning - not merely if the word "main" disappears.
    """
    src, repo, sha = _checkout(tmp_path, detach=False)
    assert _git(src, "rev-parse", "--abbrev-ref", "HEAD") == "main"

    r = _install(tmp_path, src, repo)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "branch main" in out, out
    # the pin was used and it was said out loud
    assert sha[:12] in out, out
    prefix = tmp_path / "root" / "opt" / "solus"
    # detached, at the commit that was asked for - not on a name that can move
    assert _git(prefix, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD", out
    assert _git(prefix, "rev-parse", "HEAD") == sha, out


def test_a_tree_that_is_not_a_checkout_still_installs_main(tmp_path):
    """A tarball, or a copy without .git: no branch and no commit to name, so
    the ref is main. The point is that it is a ref at all."""
    src, repo, _sha = _checkout(tmp_path, detach=False)
    shutil.rmtree(src / ".git")

    r = _install(tmp_path, src, repo)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "branch main" in out, out
    assert (tmp_path / "root" / "opt" / "solus" / "backend"
            / "requirements.txt").exists(), out
