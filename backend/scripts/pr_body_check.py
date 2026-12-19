"""A PR body that names an issue says whether it closes it.

WHY THIS EXISTS (12-19): four issues stayed open behind merged PRs because the
"Closes #N" line lived in a comment rather than in the body. GitHub only closes
from the body, so the fix landed, the issue stayed open, and somebody had to
verify each one by hand the next day - twice in one night.

The rule is mechanical and narrow: if the body names an issue number, it has to
carry a closing line for one of them. A body that names issues and closes none
is refused, because that is exactly the shape that leaves an orphan. A body
that says "Refs #12" on purpose is fine: it carries a line that names the
issue, which is the difference between "I meant to link this" and "I forgot".
"""
import re
import sys

# a closing line is a phrase and an issue number, wherever it sits in the
# body: GitHub reads the phrase, not the line position
CLOSES = re.compile(
    r"(?i)\b(?:clos(?:e|es|ed)|fix(?:es|ed)?|resolv(?:e|es|ed))\s*:?\s*#\d+")
REFS = re.compile(r"(?i)\brefs?\s*:?\s*#\d+")
ISSUE = re.compile(r"(?<![\w/])#(\d+)\b")


def named(body: str) -> list:
    return sorted({int(n) for n in ISSUE.findall(body or "")})


def verdict(body: str) -> tuple:
    """(ok, message). A body with no issue number passes: not every PR has
    one, and this check is about the ones that do."""
    body = body or ""
    nums = named(body)
    if not nums:
        return True, "no issue number in the body: nothing to close"
    if CLOSES.search(body):
        return True, "closing line present"
    if REFS.search(body):
        return True, ("a Refs line names the issue and no closing line: "
                      "linked, not closed, on purpose")
    return False, (
        "the body names " + ", ".join(f"#{n}" for n in nums)
        + " and carries no closing line. If this PR fixes one, add "
        "'Closes #N' to the body (a Closes line in a comment closes nothing). "
        "If it only relates, say 'Refs #N'.")


def main(argv: list) -> int:
    path = argv[1] if len(argv) > 1 else ""
    try:
        body = open(path, encoding="utf-8").read()
    except OSError as e:
        print(f"cannot read the body at {path}: {e}")
        return 2
    ok, why = verdict(body)
    print(("ok: " if ok else "REFUSED: ") + why)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
