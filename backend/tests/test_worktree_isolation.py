"""A worker's own copy of a git checkout (row 71, 12-17).

Ported from NousResearch/hermes-agent, agent/subagents/worktree.py (MIT). The
properties worth pinning are the ones that lose his work when they are wrong:
a tree is removed only on proof, a tree that cannot be made is a downgrade and
not a failure, and a repo's own .git/config never runs code because we asked.
"""
import json
import os
import subprocess

from stick import tools, worktree
from test_core import make_app, run


def _git(*args, cwd=None):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c",
                           "user.name=t", *args], cwd=cwd, capture_output=True,
                          text=True)


def _repo(tmp_path):
    d = str(tmp_path / "repo")
    os.makedirs(d)
    _git("init", "-q", cwd=d)
    with open(os.path.join(d, "a.txt"), "w") as f:
        f.write("x")
    _git("add", ".", cwd=d)
    _git("commit", "-qm", "init", cwd=d)
    return d


def test_a_lane_gets_its_own_tree_and_branch(tmp_path):
    repo = _repo(tmp_path)
    info = worktree.create(repo, "lane1")
    assert info and os.path.isdir(info["path"])
    assert info["path"] == os.path.join(repo, ".worktrees", "lane1")
    assert info["branch"] == "solus-worker/lane1"
    assert info["base_commit"]
    # the parent's status is not polluted by the copy
    assert ".worktrees/" in open(os.path.join(repo, ".gitignore")).read()


def test_a_tree_with_nothing_in_it_is_removed(tmp_path):
    repo = _repo(tmp_path)
    info = worktree.create(repo, "lane1")
    got = worktree.finish(info)
    assert got["pruned"] is True, got
    assert not os.path.isdir(info["path"])


def test_a_tree_with_a_commit_is_kept_and_says_why(tmp_path):
    repo = _repo(tmp_path)
    info = worktree.create(repo, "lane2")
    with open(os.path.join(info["path"], "b.txt"), "w") as f:
        f.write("y")
    _git("add", ".", cwd=info["path"])
    _git("commit", "-qm", "work", cwd=info["path"])
    got = worktree.finish(info)
    assert got["commits"] == 1 and got["pruned"] is False, got
    assert "kept" in got["note"] and info["branch"] in got["note"]
    assert os.path.isdir(info["path"])


def test_a_tree_with_an_uncommitted_edit_is_kept(tmp_path):
    repo = _repo(tmp_path)
    info = worktree.create(repo, "lane3")
    with open(os.path.join(info["path"], "b.txt"), "w") as f:
        f.write("y")
    got = worktree.finish(info)
    assert got["dirty"] is True and got["pruned"] is False, got


def test_a_probe_that_did_not_answer_keeps_the_tree(tmp_path):
    """Destructive cleanup needs affirmative proof. A base commit nobody
    recorded is a count nobody measured, and "0 commits, clean" from an
    unmeasured count is the reading that loses his work."""
    repo = _repo(tmp_path)
    info = worktree.create(repo, "lane4")
    info["base_commit"] = ""
    got = worktree.finish(info)
    assert got["inspection_failed"] is True and got["pruned"] is False, got
    assert "UNKNOWN" in got["note"]
    assert os.path.isdir(info["path"])


def test_outside_a_checkout_it_is_a_downgrade_not_a_failure(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert worktree.create(str(plain), "lane") is None
    assert worktree.create("/nonexistent/nope", "lane") is None


def test_a_lane_name_cannot_escape_the_worktrees_directory(tmp_path):
    repo = _repo(tmp_path)
    for bad in ("../outside", "a/b", "", "x" * 41):
        assert worktree.create(repo, bad) is None, bad


def test_a_repo_hook_does_not_run_when_we_ask_git_a_question(tmp_path):
    """`worktree add` runs hooks named by whatever .git/config is in the
    tree, and this runs unattended."""
    repo = _repo(tmp_path)
    marker = str(tmp_path / "hook-ran")
    hook = os.path.join(repo, ".git", "hooks", "post-checkout")
    with open(hook, "w") as f:
        f.write(f"#!/bin/sh\ntouch {marker}\n")
    os.chmod(hook, 0o755)
    worktree.create(repo, "lane5")
    assert not os.path.exists(marker)


def test_the_tool_creates_and_finishes_a_lane(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    repo = _repo(tmp_path)
    ctx = tools.ToolContext(app.cfg, app.store)
    out = str(run(tools.run_tool("worktree", {"op": "create", "lane": "row71",
                                              "repo": repo}, ctx, app)))
    assert "solus-worker/row71" in out, out
    got = json.loads(str(run(tools.run_tool(
        "worktree", {"op": "finish", "lane": "row71"}, ctx, app))))
    assert got["pruned"] is True, got
    srv.stop()


def test_the_tool_says_so_when_there_is_no_checkout(tmp_path):
    app, srv = make_app(str(tmp_path), {"front": [{"content": "x"}],
                                        "worker": [{"content": "x"}]})
    ctx = tools.ToolContext(app.cfg, app.store)
    out = str(run(tools.run_tool("worktree", {"op": "create", "lane": "row71",
                                              "repo": str(tmp_path)}, ctx, app)))
    assert out.startswith("no worktree"), out
    assert "nothing was changed" in out, out
    srv.stop()
