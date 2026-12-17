"""A worker's own copy of a git checkout (row 71, 12-17).

Ported from NousResearch/hermes-agent, agent/subagents/worktree.py (MIT) - the
file read, not a summary of it. Their module gives a delegated child a git
worktree so its edits cannot touch the tree the parent is reading from; ours
has had the other kind of night five times: two things at once in one clone,
corrupt packs, half-applied patches, a branch cut from a main that had moved.

What we kept, because it is the part that is hard to get right:

* ONE TREE PER LANE, at <repo>/.worktrees/<lane> on branch solus-worker/<lane>,
  and .worktrees/ added to .gitignore so the parent's status stays clean.
* A SILENT DOWNGRADE when it cannot be done - not a repo, an unborn HEAD, an
  add that fails - returns None and the caller carries on in the parent's
  directory. A worktree that cannot be made must never be a reason a job
  fails.
* CLEANUP REQUIRES PROOF. A tree is removed only when the commit count and
  the status probe BOTH succeeded and both say nothing was done. Anything
  else - a probe that failed, a base commit never recorded - keeps the tree
  and says so in the payload, because "0 commits, clean" read from a failed
  probe is a claim nobody measured, and the cost of keeping a tree is disk
  while the cost of removing one is his work.
* git runs with hooks off and prompts off: `worktree add` and `branch -D`
  run hooks named by whatever .git/config is in the tree, and this runs
  unattended.

What we did not take: their archive-to-ref path (a dirty tree is kept here,
not snapshotted), their LSP release and sweep machinery (there is none in
this product), and their space pre-flight (the disk check already exists for
files).
"""
from __future__ import annotations

import os
import re
import subprocess

_TIMEOUT = 30
_LANE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")


def _env() -> dict:
    """git with no prompts and no hooks: this runs unattended, and a repo's
    own .git/config must not get to run code because we asked it a question."""
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_ASKPASS": "/bin/true"})
    return env


def _git(args, cwd, hooks_off=True):
    """Run git; never raises on a non-zero exit, and never raises at all."""
    argv = ["git"]
    if hooks_off:
        argv += ["-c", "core.hooksPath=/dev/null"]
    argv += list(args)
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                              timeout=_TIMEOUT, env=_env())
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(argv, 1, "", str(e))


def repo_root(path: str) -> str | None:
    """The checkout `path` belongs to: the nearest ancestor (itself included)
    with a .git entry - a directory for a main checkout, a file for a linked
    worktree, so a worktree is its own root. None outside any checkout."""
    try:
        cur = os.path.realpath(os.path.expanduser(str(path or "")))
    except (OSError, ValueError):
        return None
    if not cur:
        return None
    if not os.path.isdir(cur):
        cur = os.path.dirname(cur)
    for cand in (cur, *reversed([os.path.dirname(cur)[:i] for i in range(
            len(os.path.dirname(cur)), 0, -1)])):
        if cand and os.path.exists(os.path.join(cand, ".git")):
            return cand
    return None


def _gitignore(repo: str) -> None:
    """Best effort: keep .worktrees/ out of the parent's status."""
    path = os.path.join(repo, ".gitignore")
    try:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                have = f.read().splitlines()
        except FileNotFoundError:
            have = []
        if ".worktrees/" in have:
            return
        with open(path, "a", encoding="utf-8") as f:
            if have and have[-1].strip():
                f.write("\n")
            f.write(".worktrees/\n")
    except OSError:
        pass


def create(repo: str, lane: str) -> dict | None:
    """A worktree for one lane, or None when it cannot be made (never raises).

    None means "carry on in the parent's directory", not "the job failed".
    """
    root = repo_root(repo)
    if not root or not _LANE.match(str(lane or "")):
        return None
    wt = os.path.join(root, ".worktrees", str(lane))
    branch = f"solus-worker/{lane}"
    base = _git(["rev-parse", "HEAD"], cwd=root)
    if base.returncode != 0 or not base.stdout.strip():
        return None                      # unborn HEAD: nothing to branch from
    try:
        os.makedirs(os.path.dirname(wt), exist_ok=True)
    except OSError:
        return None
    _gitignore(root)
    add = _git(["worktree", "add", wt, "-b", branch, "HEAD"], cwd=root)
    if add.returncode != 0:
        return None
    return {"path": wt, "branch": branch, "repo_root": root,
            "base_commit": base.stdout.strip()}


def _payload(info: dict) -> dict:
    return {"path": info.get("path", ""), "branch": info.get("branch", ""),
            "commits": 0, "dirty": False, "pruned": False}


def _unproven(payload: dict, why: str, what: str) -> dict:
    """Say in the payload what was not measured, because the caller only sees
    the payload: "0 commits, clean" from a failed probe reads as "the worker
    did nothing", and that is the one reading that loses his work."""
    payload["inspection_failed"] = True
    payload["note"] = (
        f"could not inspect the worktree ({why}): {what} UNKNOWN, so nothing "
        f"was removed. It is at {payload['path']} on {payload['branch']}.")
    return payload


def finish(info: dict, prune: bool = True) -> dict:
    """Inspect a lane's worktree and remove it only when it proves empty.

    Removed when commits == 0 AND the tree is clean AND both probes answered.
    Kept, with the reason in the payload, in every other case.
    """
    payload = _payload(info)
    path = payload["path"]
    if not path or not os.path.isdir(path):
        payload["pruned"] = True         # nothing on disk to lose
        return payload
    base = str(info.get("base_commit") or "")
    if not base:
        return _unproven(payload, "no base commit was recorded", "commits")
    counted = _git(["rev-list", "--count", f"{base}..HEAD"], cwd=path)
    if counted.returncode != 0:
        return _unproven(payload, "rev-list failed", "commits")
    try:
        payload["commits"] = int(counted.stdout.strip() or 0)
    except ValueError:
        return _unproven(payload, "rev-list said something unreadable", "commits")
    status = _git(["status", "--porcelain", "--untracked-files=normal"], cwd=path)
    if status.returncode != 0:
        return _unproven(payload, "status failed", "dirty")
    payload["dirty"] = bool(status.stdout.strip())
    if payload["commits"] or payload["dirty"]:
        payload["note"] = (
            f"the worktree is kept at {path} on branch {payload['branch']}: "
            f"{payload['commits']} commit(s), "
            f"{'uncommitted changes' if payload['dirty'] else 'clean'}. "
            "Review or merge the branch before removing it.")
        return payload
    if not prune:
        return payload
    root = str(info.get("repo_root") or path)
    removed = _git(["worktree", "remove", "--force", path], cwd=root)
    if removed.returncode == 0:
        _git(["branch", "-D", payload["branch"]], cwd=root)
        payload["pruned"] = True
    else:
        payload["note"] = (f"nothing was done in it, but git refused to "
                           f"remove it ({removed.stderr.strip()[:120]}); it is "
                           f"at {path}.")
    return payload


def note(info: dict) -> str:
    """The block a worker is given so it works inside its own tree."""
    return (
        "\n\n[YOUR OWN COPY OF THE REPO] Work in this worktree, not the main "
        f"checkout: {info.get('path')}\n"
        f"Its branch is {info.get('branch')}. Every edit and every shell "
        "command belongs inside that directory. Commit what you change; a "
        "tree with nothing in it is removed when you finish, and one with "
        "work is kept for him to review.")
