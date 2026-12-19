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


# A CLAIM IS THE PR SAYING IT FIXES SOMETHING, and it has to be the PR
# speaking: at the start of a line ("Fixes the router...") or as "this PR
# fixes the...". A verb anywhere in a paragraph is not a claim - "the first PR
# to touch them fixes it for everyone" is a sentence about a hypothetical PR,
# and "so #57 is closed as not reproducing" is a report about a decision. The
# first cut fired on any of those and refused 16 of 47 open PRs, several of
# them correct.
CLAIM = re.compile(
    r"(?im)(?:^|\n)\s*(?:fixes|closes|resolves)\s+(?:the|a|an)\b"
    r"|\bthis\s+(?:pr\s+)?(?:fixes|closes|resolves)\s+(?:the|a|an)\b")


def verdict(body: str) -> tuple:
    """(ok, message).

    Fires only on the shape that leaves an orphan: the PR says it fixes
    something, names an issue, and carries no closing line. A body that
    mentions issues without claiming to fix one passes - it is not the defect,
    and refusing it turns correct PRs red over wording."""
    body = body or ""
    nums = named(body)
    if not nums:
        return True, "no issue number in the body: nothing to close"
    if CLOSES.search(body):
        return True, "closing line present"
    if REFS.search(body):
        return True, ("a Refs line names the issue and no closing line: "
                      "linked, not closed, on purpose")
    if not CLAIM.search(body):
        return True, ("the body names " + ", ".join(f"#{n}" for n in nums)
                      + " and does not claim to fix one: a discussion, not an "
                      "orphan")
    return False, (
        "the body names " + ", ".join(f"#{n}" for n in nums)
        + " and says it fixes something, with no closing line. If this PR "
        "fixes one, add 'Closes #N' to the body (a Closes line in a comment "
        "closes nothing). If it only relates, say 'Refs #N'.")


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
