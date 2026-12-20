"""A generated line that names a commit has to name one this tree contains.

WHY THIS EXISTS (12-20). Two lines in `docs/` are written by a script and
stamp themselves with the commit they describe: the board's completion
sentence ("completion count at `<sha>`") and the audit's header ("Computed at
`<sha>`"). Both invited a reader to recompute the figures at that commit. Both
named a commit this repository does not have - `c22426aad` and
`637c98c6...` - because the fifth rebuild replaced the trees they were
computed at, and a line that says "recompute at that commit" about a commit
nobody can open is a stamp that reads as provenance and is not.

Nothing failed. The check that read the completion sentence compared the
figures at the commit it named, which it did well, and the only thing it could
say about a commit that was not there was to skip. The audit's header was
checked for a 40-character hex shape, which a made-up sha satisfies.

So the rule is here, once, for both instruments:

  * a generated line that names a commit names one `git cat-file` resolves in
    this tree, and one that is an ancestor of `HEAD`;
  * the generator that writes such a line refuses to write one it cannot back
    (`score_audit.py --completion`, and `write_markdown` for the audit doc).

A shallow clone cannot answer either question for a commit it does not carry:
`HEAD` is there and the history behind it is not. That is reported as
unchecked with the reason, never as a pass - a check that cannot look says so
(#123), and it must not say "fine".
"""
import os
import re
import subprocess

REPO = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

#: The shapes a generator writes when it stamps a commit. Two, because two
#: scripts write one each; the name is what the failure message calls the line
#: so a reader knows which generator to run.
STAMPS = (
    ("completion sentence",
     re.compile(r"completion count at `([0-9a-f]{7,40})`")),
    ("audit stamp",
     re.compile(r"Computed at `([0-9a-f]{7,40})`")),
)


def _git(repo, *args, timeout=20):
    try:
        return subprocess.run(["git", "-C", repo, *args], capture_output=True,
                              text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def head(repo=None) -> str:
    """The commit this tree is at, or "" when git cannot say."""
    out = _git(repo or REPO, "rev-parse", "HEAD")
    return out.stdout.strip() if out is not None and out.returncode == 0 else ""


def shallow(repo=None) -> bool:
    """Whether this clone is cut short, so a commit's absence means nothing."""
    out = _git(repo or REPO, "rev-parse", "--is-shallow-repository")
    return out is not None and out.stdout.strip() == "true"


def in_tree(sha: str, repo=None) -> bool:
    """Whether `sha` resolves to a commit in this repository at all."""
    out = _git(repo or REPO, "cat-file", "-e", f"{sha}^{{commit}}")
    return out is not None and out.returncode == 0


def is_ancestor(sha: str, repo=None, rev: str = "HEAD") -> bool:
    """Whether `sha` is on this branch's history, not merely somewhere."""
    out = _git(repo or REPO, "merge-base", "--is-ancestor", sha, rev)
    return out is not None and out.returncode == 0


def found(text: str) -> list:
    """Every stamp line in `text`, as (line number, line, name, sha)."""
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        for name, pattern in STAMPS:
            for m in pattern.finditer(line):
                out.append((i, line, name, m.group(1)))
    return out


def problems(text: str, repo=None) -> list:
    """Every stamp in `text` that cannot be backed, in the order they appear.

    Each entry is {line, sha, name, status, detail}. `status` is "failed" for
    a commit this tree does not contain or does not descend from, and
    "unchecked" for one a shallow clone cannot rule either way - the caller
    decides what unchecked means, but it is never a pass.
    """
    repo = repo or REPO
    out = []
    cut = None
    for line_no, line, name, sha in found(text):
        if in_tree(sha, repo):
            if is_ancestor(sha, repo):
                continue
            out.append({
                "line": line_no, "sha": sha, "name": name,
                "status": "failed",
                "detail": (f"the {name} names {sha}, which is in this "
                           f"repository but not an ancestor of HEAD: the "
                           f"figures describe a branch this tree does not "
                           f"descend from")})
            continue
        if cut is None:
            cut = shallow(repo)
        if cut:
            out.append({
                "line": line_no, "sha": sha, "name": name,
                "status": "unchecked",
                "detail": (f"the {name} names {sha}, which this clone does "
                           f"not carry and cannot rule out: it is shallow, so "
                           f"the history behind HEAD is cut. A full clone "
                           f"answers this")})
            continue
        out.append({
            "line": line_no, "sha": sha, "name": name, "status": "failed",
            "detail": (f"the {name} names {sha}, which this tree does not "
                       f"contain: regenerate it at the head that will merge "
                       f"(scripts/score_audit.py --completion) instead of "
                       f"editing the line")})
    return out


def backable(sha: str, repo=None) -> str:
    """Why `sha` cannot be stamped, or "" when it can.

    The generators ask this before they write. A stamp is a claim that the
    figures can be recomputed at that commit, so it is written only when that
    commit is in the tree this file is being committed to.
    """
    if not sha:
        return "no commit to name: git could not say which tree this is"
    repo = repo or REPO
    if not in_tree(sha, repo):
        return (f"{sha} is not in this tree, so the line would invite a "
                f"recompute nobody can run")
    if not is_ancestor(sha, repo):
        return (f"{sha} is in this repository but not an ancestor of HEAD, "
                f"so the figures do not describe this branch")
    return ""
