"""The top findings, as a branch he can take one commit at a time.

A batch of fixes that arrives as one commit is a batch he has to take whole
or unpick by hand. This makes one commit per finding on a new branch, so he
can take the first two and drop the third, and every commit stands on its
own: the tests run AT that commit, not only at the end.

A finding that cannot be fixed mechanically is left out of the branch and
listed with what it would take. A fix whose tests fail is put back and left
out too, with the failure named. Only a file that had a finding is ever
staged, so nothing else in the tree can be swept into a commit by accident.

The branch is created from the current HEAD and nothing else is touched: no
main, no merge, no push.
"""
from __future__ import annotations

import os
import subprocess

from . import codepatch
from . import gitrun
from . import hygiene
from . import repo
from . import reviewfix

MAX_TAKE = 10


class BatchError(Exception):
    """The batch was not made, and this is why - in his words."""


def _git(root: str, args: list, check: bool = True) -> str:
    try:
        # A REPO HOOK DOES NOT RUN FOR A BATCH FIX (#184): this module
        # commits, and it ran git with the repo's hooks armed while
        # worktree's copy refused them - so a hook in the repo got the
        # agent's privileges.
        res = subprocess.run(gitrun.argv(args), cwd=root, capture_output=True,
                             text=True, timeout=120, env=gitrun.env())
    except (OSError, subprocess.SubprocessError) as e:
        raise BatchError("git could not be run: %s" % e)
    if check and res.returncode != 0:
        raise BatchError("git %s failed: %s"
                         % (" ".join(args),
                            (res.stderr or res.stdout or "").strip()[:300]))
    return res.stdout


def _clean(root: str) -> bool:
    return not _git(root, ["status", "--porcelain"]).strip()


def message(finding: dict, change: dict) -> str:
    """The commit message: the finding, the file, what it costs him."""
    return ("%s: %s\n\n"
            "Found by the sweep at %s:%d.\n\n"
            "Why it matters: %s\n\n"
            "The change: %s\n"
            % (finding["class"], os.path.basename(finding["path"]),
               os.path.basename(finding["path"]), finding["line"],
               finding["cost"], change["why"]))


def build(root: str, branch: str = "", limit: int = 5, test: str = "",
          sweep: dict | None = None, keep: str = "") -> dict:
    """One commit per fixable finding, on a new branch.

    `keep` is the data dir where the version of each file as it was is put
    before this overwrites it, so a fix that goes wrong can be put back. A
    batch that rewrites files with nothing kept is how a file's previous
    content disappears (12-16)."""
    if not _clean(root):
        raise BatchError("the tree has uncommitted changes, so a commit per "
                         "finding would mix them together. Commit or stash "
                         "them first and I will make the branch.")
    got = sweep or hygiene.sweep(root)
    findings = got.get("findings") or []
    if not findings:
        raise BatchError("the sweep found nothing to fix")
    branch = branch or ("solus-fixes-%s" % os.strftime("%Y%m%d-%H%M%S"))
    n = max(1, min(int(limit or 5), MAX_TAKE))
    out = {"branch": branch, "commits": [], "left": [], "taken": 0,
           "text": ""}
    made = False
    for finding in findings[:n]:
        try:
            change = reviewfix.propose(
                finding, open(finding["path"], encoding="utf-8",
                              newline="").read())
        except reviewfix.FixError as e:
            out["left"].append({"finding": finding, "why": str(e)})
            continue
        path = finding["path"]
        before = open(path, encoding="utf-8", newline="").read()
        done = codepatch.apply(path, change["old"], change["new"],
                               keep=keep, root=root)
        if not done["ok"]:
            codepatch._write(path, before)
            out["left"].append({"finding": finding, "why": done["why"]})
            continue
        # THE TESTS RUN AT THIS COMMIT, not at the end of the batch
        conv = codepatch.conventions_for(path)
        cmd = test.strip() if test else conv.get("test", "")
        result = {"ran": False, "ok": True, "why": "", "output": ""}
        if cmd:
            where = conv.get("cwd") or conv.get("root") or os.path.dirname(path)
            scoped = repo.scoped_test(cmd, [path], where)
            result = codepatch.run_tests(scoped, where)
            result["command"] = scoped
        if result.get("ran") and not result.get("ok"):
            codepatch._write(path, before)
            out["left"].append({"finding": finding,
                                "why": "the tests failed with it in place (%s)"
                                       % (result.get("why") or "failed")})
            continue
        if not made:
            # the branch is made only when there is a fix to put on it, so a
            # batch that fixes nothing leaves no empty branch behind
            _git(root, ["checkout", "-q", "-b", branch])
            made = True
        # ONLY THE FILE THE FINDING WAS IN
        _git(root, ["add", "--", os.path.relpath(path, root)])
        _git(root, ["-c", "user.name=solus-agent",
                    "-c", "user.email=agent@stick.local",
                    "commit", "-q", "-m", message(finding, change)])
        head = _git(root, ["rev-parse", "--short", "HEAD"]).strip()
        out["taken"] += 1
        out["commits"].append({"finding": finding, "head": head,
                               "tests": result, "diff": done["diff"]})
    if not made:
        out["branch"] = ""
    out["text"] = render(out, len(findings), n)
    return out


def render(out: dict, total: int, wanted: int) -> str:
    lines = []
    if not out["branch"]:
        lines.append("I made no branch: none of the top %d findings could be "
                     "fixed without guessing." % wanted)
    else:
        lines.append("Branch %s: %d commit%s, one per finding."
                     % (out["branch"], len(out["commits"]),
                        "" if len(out["commits"]) == 1 else "s"))
        for c in out["commits"]:
            f = c["finding"]
            lines.append("")
            lines.append("  %s  %s - %s:%d"
                         % (c["head"], f["class"],
                            os.path.basename(f["path"]), f["line"]))
            t = c["tests"]
            if not t.get("ran"):
                lines.append("    no test command was found, so nothing was "
                             "run at this commit")
            elif t.get("ok"):
                lines.append("    tests passed at this commit")
            else:
                lines.append("    tests FAILED at this commit")
    if out["left"]:
        lines.append("")
        lines.append("Left out (%d):" % len(out["left"]))
        for item in out["left"]:
            f = item["finding"]
            lines.append("  %s - %s:%d - %s"
                         % (f["class"], os.path.basename(f["path"]),
                            f["line"], item["why"][:160]))
    lines.append("")
    lines.append("Took %d of the top %d findings the sweep offered (of %d in "
                 "the repo). Nothing outside those files was staged, and no "
                 "branch was merged or pushed."
                 % (out["taken"], wanted, total))
    return "\n".join(lines)
