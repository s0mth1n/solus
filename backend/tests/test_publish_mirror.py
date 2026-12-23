"""publish_mirror.sh must build the pointer on the commit it was given.

Live 12-11: the script committed mirror/POINTER.json in whatever checkout
called it, so a caller whose branch had moved on got a pointer commit
carrying its later commits - and the tree check refused AFTER the mirror
had been pushed, which is a half-publish from the outside. The builder
resolved that one by hand; a tool that needs a careful human is not a tool.
"""
import os
import pathlib
import subprocess

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "publish_mirror.sh"


def _git(cwd, *args, env=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                          text=True, env=env, check=True).stdout.strip()


def _repo_with_a_moved_on_branch(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "backend" / "stick").mkdir(parents=True)
    (repo / "scripts" / "publish_mirror.sh").write_text(SCRIPT.read_text())
    (repo / "backend" / "stick" / "agent.py").write_text("def f():\n    return 1\n")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               HOME=str(tmp_path))
    _git(repo, "init", "-q", ".", env=env)
    _git(repo, "add", "-A", env=env)
    _git(repo, "commit", "-qm", "code", env=env)
    code = _git(repo, "rev-parse", "HEAD", env=env)
    # the caller's branch moves on, which is what broke it
    (repo / "LATER.txt").write_text("later\n")
    _git(repo, "add", "-A", env=env)
    _git(repo, "commit", "-qm", "moved on", env=env)
    return repo, code, env


def test_the_pointer_is_built_on_the_commit_it_was_given(tmp_path):
    repo, code, env = _repo_with_a_moved_on_branch(tmp_path)
    bare = tmp_path / "bare.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare), env=env)
    # a mirror branch that already exists, as it does in the real repo: without
    # it the OLD script could not even start (its orphan worktree fallback
    # passed -b with --detach), and that crash would hide the defect this test
    # is for - a pointer committed on the caller's head
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "mirror").mkdir()
    (seed / "mirror" / "README.md").write_text("seed\n")
    _git(seed, "init", "-q", ".", env=env)
    _git(seed, "add", "-A", env=env)
    _git(seed, "commit", "-qm", "seed", env=env)
    _git(seed, "push", "-q", str(bare), "HEAD:refs/heads/mirror/agent", env=env)
    # a trunk to hang the pointer on: the script reads it before pushing
    # anything and refuses without it
    _git(seed, "push", "-q", str(bare), "HEAD:refs/heads/main", env=env)
    # the real repo carries a local mirror/agent branch; give the caller one
    # too, so the OLD script's first worktree attempt succeeds and the defect
    # this test is for is the one that shows
    _git(repo, "branch", "mirror/agent", "HEAD", env=env)
    head_before = _git(repo, "rev-parse", "HEAD", env=env)

    run_env = dict(env, MIRROR_WT=str(tmp_path / "wt"))
    out = subprocess.run(
        ["sh", "scripts/publish_mirror.sh", code, str(bare)],
        cwd=repo, capture_output=True, text=True, env=run_env)
    pushed = _git(repo, "ls-remote", str(bare), "refs/heads/mirror/agent",
                  env=env)
    assert out.returncode == 0, (
        "the publish failed, and the remote's mirror/agent is now "
        + (pushed or "absent") + " - that is a half-publish from the "
        "outside, which is the defect this test exists for\n"
        + out.stderr[-1500:])

    # the caller's checkout is untouched
    assert _git(repo, "rev-parse", "HEAD", env=env) == head_before, (
        "the publish moved the caller's HEAD")

    line = [l for l in out.stdout.splitlines() if l.startswith("POINTER_COMMIT=")]
    assert line, out.stdout[-1000:]
    pointer = line[0].split("=", 1)[1]
    # and the pointer is a child of the code commit, changing the pointer only
    assert _git(repo, "rev-parse", pointer + "^", env=env) == code
    assert _git(repo, "diff", "--name-only", code, pointer,
                env=env) == "mirror/POINTER.json"
    # the mirror really went to the remote, and it names the code commit
    remote = _git(repo, "ls-remote", str(bare), "refs/heads/mirror/agent",
                  env=env)
    assert remote, "nothing was pushed to mirror/agent"

    # AND THE COMMIT TO PUSH TO MAIN IS BUILT AND PROVED HERE. On 12-11 main
    # briefly carried the gated source with no mirror/POINTER.json, because
    # the caller built main's commit from the code commit's tree: anyone
    # reading main through the mirror found no pointer. The script now names
    # the commit and refuses if its tree is not the pointer commit's.
    main_line = [l for l in out.stdout.splitlines() if l.startswith("MAIN_COMMIT=")]
    assert main_line, ("the script did not name the commit to push to main:\n"
                       + out.stdout[-1500:])
    main_commit = main_line[0].split("=", 1)[1]
    assert _git(repo, "rev-parse", main_commit + "^{tree}", env=env) == \
        _git(repo, "rev-parse", pointer + "^{tree}", env=env), (
        "main's tree is not the pointer commit's tree")
    trunk = _git(seed, "rev-parse", "HEAD", env=env)
    assert _git(repo, "rev-parse", main_commit + "^", env=env) == trunk, (
        "the commit for main is not parented on the trunk the remote holds")
    # the gated source is byte-identical in the commit that goes to main
    assert _git(repo, "rev-parse", main_commit + ":backend/stick/agent.py",
                env=env) == _git(repo, "rev-parse",
                                 code + ":backend/stick/agent.py", env=env)
    # and it differs from the code commit by the pointer and nothing else
    assert _git(repo, "diff", "--name-only", code, main_commit,
                env=env) == "mirror/POINTER.json"

    # A SECOND PUBLISH IN THE SAME WORKTREE MUST ALSO WORK. The first real
    # publish of the assembly path refused with exit 128 - "'...ptr' is a
    # missing but already registered worktree" - because the pointer worktree
    # was removed without being unregistered. Every run of this test used a
    # fresh MIRROR_WT path, which is why it passed and the real one did not.
    out2 = subprocess.run(
        ["sh", "scripts/publish_mirror.sh", code, str(bare)],
        cwd=repo, capture_output=True, text=True, env=run_env)
    assert out2.returncode == 0, ("the second publish in the same worktree "
                                  "refused:\n" + out2.stderr[-1500:])
    assert "MAIN_COMMIT=" in out2.stdout, out2.stdout[-800:]
