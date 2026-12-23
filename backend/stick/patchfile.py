"""An edit he does not want applied yet, as a patch he can apply himself.

He works with agents that expect patches, and with no git writes the only
way a change can live is in the working tree. So a change can be exported as
a standard unified diff - the same one `git diff` would produce - with
repo-relative paths and no absolute path anywhere in it.

A patch that has not been proven to apply is worse than no patch, so nothing
is handed over until it has been applied to a CLEAN COPY of the same files in
a temp tree and every result compared byte for byte with the text the edit
would have produced. If it does not apply there, or the result differs, the
caller gets a refusal rather than a file.

Nothing here writes to the repo: the only writes are the patch itself and
the temp tree it is proven in.
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import tempfile

from . import cmdhist
from . import codepatch

MAX_BYTES = 2_000_000

_ABS = re.compile(r"(^|[\s\"'(=])(/home/|/Users/|/tmp/|/var/folders/|"
                  r"[A-Za-z]:\\\\)")
_TEMPISH = re.compile(r"/\.stick-editset/|\.stick-edit\b|/tmp/tmp|"
                      r"pytest-of-")


class PatchError(Exception):
    """The patch was not exported, and this is why - in his words."""


def _rel(path: str, root: str) -> str:
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        raise PatchError("%s is not under the project folder, so a patch "
                         "would have to carry an absolute path"
                         % os.path.basename(path))
    if rel.startswith(".."):
        raise PatchError("%s is outside the project folder, so a patch would "
                         "have to carry an absolute path"
                         % os.path.basename(path))
    return rel.replace(os.sep, "/")


def build(parts: list, root: str) -> str:
    """The unified diff, exactly as git writes one."""
    chunks = []
    for p in parts:
        rel = _rel(p["path"], root)
        before, after = p["before"], p["after"]
        if not before.endswith("\n") or not after.endswith("\n"):
            raise PatchError(
                "%s does not end with a newline, which a patch cannot express "
                "without a marker I will not fake. Make the edit in place "
                "instead." % rel)
        body = "".join(difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile="a/" + rel, tofile="b/" + rel, n=3))
        if not body:
            raise PatchError("%s would not change, so there is no patch to "
                             "export for it" % rel)
        chunks.append("diff --git a/%s b/%s\n%s" % (rel, rel, body))
    return "".join(chunks)


def _refuse_bad_content(patch: str, parts: list) -> None:
    """A secret, an absolute path or a temp path never leaves in a patch."""
    added = [ln[1:] for ln in patch.splitlines()
             if ln.startswith("+") and not ln.startswith("+++")]
    for line in added:
        text, had = cmdhist.redact(line)
        if had:
            raise PatchError("that change carries a secret, so I will not "
                             "put it in a patch. Give it to me as a command "
                             "or a file instead.")
        if _TEMPISH.search(line):
            raise PatchError("that change carries a temporary path, which "
                             "would not exist anywhere else")
        if _ABS.search(line):
            raise PatchError("that change carries an absolute path (%s), "
                             "which would not apply on another machine"
                             % _ABS.search(line).group(0).strip())
    for line in patch.splitlines():
        if line.startswith(("--- ", "+++ ")) and _ABS.search(line[4:]):
            raise PatchError("the patch would carry an absolute path in its "
                             "header, so I have not written it")


def verify(patch: str, parts: list, root: str) -> str:
    """Apply it to a clean copy and compare. Returns "" or the reason."""
    tmp = tempfile.mkdtemp(prefix="solus-patch-")
    try:
        for p in parts:
            rel = _rel(p["path"], root)
            dest = os.path.join(tmp, rel)
            os.makedirs(os.path.dirname(dest) or tmp, exist_ok=True)
            with open(dest, "w", encoding="utf-8", newline="") as fh:
                fh.write(p["before"])
        pf = os.path.join(tmp, ".stick-check.patch")
        with open(pf, "w", encoding="utf-8", newline="") as fh:
            fh.write(patch)
        try:
            res = subprocess.run(["git", "apply", "--unsafe-paths",
                                  "--directory", ".", pf],
                                 cwd=tmp, capture_output=True, text=True,
                                 timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            return "I could not run git apply to check it: %s" % e
        if res.returncode != 0:
            why = (res.stderr or res.stdout or "").strip().splitlines()
            return ("the patch does not apply cleanly to a clean copy of "
                    "those files (%s), so I have not given it to you"
                    % (why[0] if why else "git apply refused it"))
        for p in parts:
            rel = _rel(p["path"], root)
            got = os.path.join(tmp, rel)
            try:
                with open(got, encoding="utf-8", newline="") as fh:
                    text = fh.read()
            except OSError:
                return "%s is missing after applying the patch" % rel
            if text != p["after"]:
                return ("applying the patch does not produce the change I "
                        "planned for %s, so I have not given it to you" % rel)
        return ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def export(edits: list, root: str, out_path: str) -> dict:
    """Build, refuse, verify, and only then write the patch file."""
    parts = []
    for e in edits:
        try:
            parts.append(codepatch.plan(str(e.get("path") or ""),
                                        str(e.get("old") or ""),
                                        str(e.get("new") or "")))
        except codepatch.EditError as err:
            raise PatchError(str(err))
    patch = build(parts, root)
    _refuse_bad_content(patch, parts)
    bad = verify(patch, parts, root)
    if bad:
        raise PatchError(bad)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="") as fh:
        fh.write(patch)
    changed = sum(1 for ln in patch.splitlines()
                  if ln[:1] in ("+", "-")
                  and not ln.startswith(("+++", "---")))
    return {"path": out_path, "patch": patch,
            "files": [_rel(p["path"], root) for p in parts],
            "changed_lines": changed}


def render(got: dict, root: str) -> str:
    """What he reads: the files, the size, the command, and where it is."""
    n = len(got["files"])
    rel = os.path.relpath(got["path"], root)
    if rel.startswith(".."):
        rel = got["path"]
    lines = ["%d file%s, %d changed line%s:"
             % (n, "" if n == 1 else "s", got["changed_lines"],
                "" if got["changed_lines"] == 1 else "s")]
    for f in got["files"]:
        lines.append("  " + f)
    lines.append("")
    lines.append("Patch: %s" % got["path"])
    lines.append("Apply it from %s with:" % root)
    lines.append("  git apply %s" % rel)
    lines.append("")
    lines.append("I checked it by applying it to a clean copy of those files "
                 "and comparing the result with the change I planned; it "
                 "matched. Nothing in your repo was changed to make it.")
    return "\n".join(lines)
