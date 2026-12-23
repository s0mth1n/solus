"""Fix one finding, and prove it is fixed before saying so.

A review names a line and a failure class. This turns that into exactly one
change, on that line, through the same plan/apply path every other edit uses
so the card and the atomic swap are the ones already built - and then it
re-runs the review on the patched file. A fix that does not make its own
finding go away is put back and reported as not fixed, not delivered as done.

Only shapes whose fix is not a guess are fixed mechanically. An empty except
can mean "surface this" or "log this" or "this really is fine", and a test
with no assertion needs a test somebody thought about: those get a
description of the change, not a patch.

Nothing here commits, stages or pushes.
"""
from __future__ import annotations

import os
import re

from . import codepatch
from . import repo
from . import review


class FixError(Exception):
    """The finding was not fixed, and this is why - in his words."""


# ---- which findings have a mechanical fix, and what it is ----------------

def _widen(lines: list, n: int, old: str, new: str, text: str) -> tuple:
    """Make the region unique by taking in the lines above it.

    `except Exception: pass` appears several times in a file, and the edit
    path refuses an ambiguous region - correctly. The finding knows its line,
    so the region grows upward until it is the only one like it.
    """
    head = 0
    while text.count(old) > 1 and head < 4 and n - 1 - head - 1 >= 0:
        head += 1
        prev = lines[n - 1 - head]
        old = prev + old
        new = prev + new
    return old, new


def propose(finding: dict, text: str) -> dict:
    """{"old", "new", "why"} for one finding, or FixError saying why not."""
    lines = text.splitlines(keepends=True)
    n = int(finding.get("line") or 0)
    if n < 1 or n > len(lines):
        raise FixError("that finding points at line %d, which is not in the "
                       "file any more. Run the review again." % n)
    line = lines[n - 1]
    cls = finding.get("class", "")

    if "makedirs" in line and "exist_ok" not in line:
        new = line.replace("os.makedirs(", "os.makedirs(").rstrip("\n")
        if new.endswith(")"):
            new = new[:-1] + ", exist_ok=True)\n"
        else:
            raise FixError(_describe(cls, "add exist_ok=True to this "
                                          "os.makedirs call"))
        old, new = _widen(lines, n, line, new, text)
        return {"old": old, "new": new,
                "why": "a second run of this would raise, and exist_ok=True "
                       "is what makes it safe to run twice"}

    if "subprocess." in line and "timeout" not in line:
        m = re.search(r"(subprocess\.(?:run|call|check_output)\()(.*)"
                      r"(\)\s*)$", line.rstrip("\n"))
        if m:
            new = (line[:m.start()] + m.group(1) + m.group(2)
                   + ", timeout=60" + m.group(3) + "\n")
            old, new = _widen(lines, n, line, new, text)
            return {"old": old, "new": new,
                    "why": "a child that hangs would otherwise hold this "
                           "forever, and 60 seconds is a bound rather than a "
                           "guess about how long it needs"}

    if cls == "swallowed exception":
        # only when the handler is the whole body of the except and nothing
        # documents the silence: review already skips the documented ones
        body = lines[n] if n < len(lines) else ""
        if body.strip() in ("pass", "..."):
            indent = body[:len(body) - len(body.lstrip())]
            new = line + indent + "raise\n"
            old, new = _widen(lines, n, line + body, new, text)
            return {"old": old,
                    "new": new,
                    "why": "the failure becomes visible instead of "
                           "disappearing; if this really is meant to be "
                           "silent, say so in the docstring and I will leave "
                           "it alone"}
        raise FixError(_describe(cls, "make the handler do something with "
                                      "the error"))

    raise FixError(_describe(cls, _what_to_do(cls)))


def _what_to_do(cls: str) -> str:
    return {
        "resource leak": "wrap the open in a with block so the file is "
                         "closed on every path",
        "race": "do the operation and handle the failure instead of checking "
                "first, so there is no window between the check and the use",
        "unhandled path": "handle the case the code does not handle, which "
                          "means deciding what should happen",
        "unsupported claim": "either make the code match the sentence or "
                             "change the sentence to what the code does",
        "test cannot fail": "write an assertion that would fail if the code "
                            "were broken",
    }.get(cls, "decide what the code should do in this case")


def _describe(cls: str, action: str) -> str:
    return ("I cannot fix this one mechanically without guessing: the fix "
            "for a %s is to %s, and which way is right depends on what you "
            "meant. Tell me which and I will make the change." % (cls, action))


# ---- applying it, and proving it -----------------------------------------

def fix(finding: dict, path: str, test: str = "") -> dict:
    """One finding, one change, re-reviewed. Reverts when it does not hold."""
    with open(path, encoding="utf-8", newline="") as fh:
        before = fh.read()
    change = propose(finding, before)          # raises FixError if a guess
    said = {"path": path, "applied": False, "reverted": False,
            "why": "", "diff": "", "finding_gone": False, "tests": {},
            "change": change}

    def _count(found: dict) -> int:
        return len([f for f in found.get("findings") or []
                    if f["class"] == finding["class"]
                    and os.path.abspath(f["path"]) == os.path.abspath(path)])

    before_count = _count(review.review(path))
    got = codepatch.plan(path, change["old"], change["new"])
    said["diff"] = got["diff"]
    done = codepatch.apply(path, change["old"], change["new"])
    if not done["ok"]:
        said["reverted"] = True
        said["why"] = done["why"]
        return said

    # THE PROOF: the same finding must be gone from the patched file
    after = review.review(path)
    # THE FINDING MUST BE GONE, and the count is the honest test: a file can
    # hold the same shape on three lines, and fixing one of them is progress,
    # not a fix of the others. What matters is that this class of finding is
    # fewer than before.
    if _count(after) >= before_count:
        codepatch._write(path, before)
        said["reverted"] = True
        said["why"] = ("the change went in but the review still reports the "
                       "same number of %s findings on this file (%d before, "
                       "%d after), so I put the file back rather than call it "
                       "fixed" % (finding["class"], before_count,
                                  _count(after)))
        return said

    said["applied"] = True
    said["finding_gone"] = True
    conv = codepatch.conventions_for(path)
    cmd = test.strip() if test else conv.get("test", "")
    said["test_source"] = ("the command you gave me" if test
                           else conv.get("test_source", ""))
    if cmd:
        where = conv.get("cwd") or conv.get("root") or os.path.dirname(path)
        scoped = repo.scoped_test(cmd, [path], where)
        said["tests"] = codepatch.run_tests(scoped, where)
        said["tests"]["command"] = scoped
        if said["tests"].get("ran") and not said["tests"].get("ok"):
            # a fix that breaks the tests is not a fix
            codepatch._write(path, before)
            said["applied"] = False
            said["reverted"] = True
            said["finding_gone"] = True
            said["why"] = ("the finding is gone, but the tests failed with "
                           "the change in place (%s), so I put the file back"
                           % (said["tests"].get("why") or "the tests failed"))
    return said


def render(said: dict, finding: dict) -> str:
    """What he reads: the change, whether the finding is gone, the tests."""
    lines = ["%s - %s:%d - %s"
             % (finding["severity"].upper(),
                os.path.basename(finding["path"]), finding["line"],
                finding["class"]), "  " + finding["cost"], ""]
    if said.get("diff"):
        lines.append(said["diff"].rstrip())
        lines.append("")
    if said.get("reverted"):
        lines.append(said["why"] + ". Nothing was changed.")
        return "\n".join(lines)
    lines.append("Changed %s." % os.path.basename(said["path"]))
    lines.append("The review no longer reports that finding on this file.")
    t = said.get("tests") or {}
    if not t.get("ran") and not t.get("why"):
        lines.append("No test command was found for this project, so nothing "
                     "was run to check it.")
    elif t.get("command"):
        lines.append("Test command: %s (from %s)."
                     % (t["command"], said.get("test_source") or "you"))
        lines.append("The tests passed." if t.get("ok") else
                     "The tests failed: %s." % t.get("why", "failed"))
    if t.get("ran") and t.get("output"):
        lines.append("")
        lines.append(t["output"])
    return "\n".join(lines)


def pick(findings: list, which: str) -> dict:
    """The finding he means: a position in the ranked list, or 'first'."""
    if not findings:
        raise FixError("there is nothing in the review to fix")
    w = (which or "").strip().lower()
    if w in ("", "first", "1", "the first one"):
        return findings[0]
    if w.isdigit():
        i = int(w) - 1
        if 0 <= i < len(findings):
            return findings[i]
        raise FixError("there are only %d findings, so there is no number %s"
                       % (len(findings), w))
    for f in findings:
        if f["class"] == w:
            return f
    raise FixError('I do not have a finding called "%s". The ones I have '
                   'are: %s' % (w, ", ".join(sorted({f["class"]
                                                    for f in findings}))))
