"""The rehearsals say what the box lacks instead of failing somewhere else (12-19).

Three ways a rehearsal failed on a box that was not broken, each reported as
something it was not:

- the upgrade and rollback rehearsals install the old revision first. A shallow clone
  does not have it; `git branch rehearsal-old` failed silently and the install
  then died at `git clone --branch rehearsal-old` with "Remote branch
  rehearsal-old not found", an install defect that was not one;
- once that install had stopped, the next step ran the prefix's python from a
  prefix that did not exist, and FileNotFoundError escaped the rehearsal, so
  the report it had built was lost;
- the fast run linked the prefix's venv python to whatever `python3` PATH
  found, so the installed agent ran on another interpreter's packages than the
  one running the rehearsal (and its tests' importorskip).
"""
import os
import subprocess
import sys

import pytest

from stick import rehearsal


def _tiny_repo(path):
    path.mkdir()
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t.invalid")
    for cmd in (["git", "init", "-q"],
                ["git", "commit", "-q", "--allow-empty", "-m", "only"]):
        subprocess.run(cmd, cwd=path, env=env, check=True)
    (path / "VERSION").write_text("1.0.0\n")
    subprocess.run(["git", "add", "VERSION"], cwd=path, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "v"], cwd=path, env=env,
                   check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path,
                          capture_output=True, text=True).stdout.strip()
    return head, env


def test_a_missing_old_revision_is_named_where_the_origin_is_made(tmp_path):
    src = tmp_path / "src"
    head, env = _tiny_repo(src)
    work = tmp_path / "t"
    work.mkdir()
    # a revision that is in no repository: the message has to name the ref the
    # pin is cut at, because that is the thing a person can fetch (#490)
    with pytest.raises(RuntimeError) as exc:
        rehearsal._fixture_origin(str(work), str(src), "0" * 40, head,
                                  dict(os.environ))
    assert rehearsal.OLD_REV_REF in str(exc.value), exc.value
    assert "--unshallow" in str(exc.value), exc.value


def test_the_needs_name_a_revision_the_checkout_does_not_have(tmp_path):
    src = tmp_path / "src"
    _tiny_repo(src)
    needs = rehearsal.old_rev_needs(str(src))
    assert any(rehearsal.OLD_REV_REF in n and "is not in" in n for n in needs), needs


def test_a_shallow_clone_holding_the_object_past_its_cut_still_lacks_it(
        tmp_path, monkeypatch):
    """The object is in the store, but a clone of this repo will not carry it.

    A fetch by sha (or a deepen) into a shallow clone leaves the old revision
    in the object store behind the shallow cut. cat-file says it is there,
    yet `git clone --bare` of the shallow repo copies only what HEAD's cut
    history reaches, so the rehearsal's origin had no old side (12-19)."""
    src = tmp_path / "src"
    head, env = _tiny_repo(src)
    first = subprocess.run(["git", "rev-list", "--max-parents=0", "HEAD"],
                           cwd=src, capture_output=True, text=True,
                           check=True).stdout.strip()
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1",
                    "file://" + str(src), str(shallow)], check=True, env=env)
    subprocess.run(["git", "-C", str(shallow), "fetch", "-q", "--depth=1",
                    "origin", first], check=True, env=env)
    assert subprocess.run(["git", "-C", str(shallow), "cat-file", "-e",
                           first + "^{commit}"]).returncode == 0
    # the tag resolves here (the object is in the store) and still does not
    # travel: a clone of this repo copies only what HEAD's cut reaches
    subprocess.run(["git", "-C", str(shallow), "tag", rehearsal.OLD_REV_REF,
                    first], check=True, env=env)
    needs = rehearsal.old_rev_needs(str(shallow))
    assert any(first[:7] in n and "--unshallow" in n for n in needs), needs


def test_a_command_that_cannot_start_is_a_result_not_a_crash(tmp_path):
    rc, out = rehearsal._run([sys.executable, "-c", "pass"], dict(os.environ),
                             cwd=str(tmp_path / "no-such-prefix" / "backend"))
    assert rc == 127, (rc, out)
    assert "no-such-prefix" in out, out


def test_the_fast_venv_is_the_interpreter_running_the_rehearsal(tmp_path):
    env = {"PATH": os.environ.get("PATH", os.defpath)}
    assert rehearsal._fast_python(str(tmp_path), env) == sys.executable
    found = subprocess.run(["sh", "-c", "command -v python3"], env=env,
                           capture_output=True, text=True).stdout.strip()
    # what install.sh does with it under SOLUS_TEST_FAST
    venv_py = tmp_path / "opt/solus/venv/bin/python"
    venv_py.parent.mkdir(parents=True)
    os.symlink(found, venv_py)
    seen = subprocess.run([str(venv_py), "-c",
                           "import sys; print(sys.prefix)"], env=env,
                          capture_output=True, text=True).stdout.strip()
    assert seen == sys.prefix, (found, seen, sys.prefix)
