"""The issue handoff between the two agents is one protocol (12-19).

Both halves live in s0mth1n/solus-workflow now: the protocol in HANDOFF.md and
the template an agent fills in. The template was carried here while the docs
moved, and a second copy of it is the duplication the move exists to remove - an
agent filling in the copy here would file into a repo whose rules no longer
describe the work.

What this file guards is that the copy stays gone and that nothing in this tree
still points a reader at a handoff template that lives here. A dangling pointer
sends an agent to a file that no longer exists, and the handoff goes quiet with
every check green - which is the failure the first version of this test was
written for.
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEMPLATE = os.path.join(".github", "ISSUE_TEMPLATE", "agent-handoff.md")
#: the file that names the template in order to guard it
SELF = os.path.relpath(os.path.abspath(__file__), ROOT)
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "build", "dist"}
SKIP_SUFFIX = (".pyc", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz",
               ".bundle", ".woff", ".woff2", ".ico")


def test_the_handoff_template_is_not_in_this_repo():
    assert not os.path.exists(os.path.join(ROOT, TEMPLATE)), (
        "the handoff template lives in s0mth1n/solus-workflow; a copy here is "
        "the duplication the docs move removed")


def test_nothing_in_the_tree_points_at_a_handoff_template_here():
    hits = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(SKIP_SUFFIX):
                continue
            path = os.path.join(base, name)
            rel = os.path.relpath(path, ROOT)
            if rel == SELF:
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    text = f.read()
            except (UnicodeDecodeError, OSError):
                continue
            if "ISSUE_TEMPLATE/agent-handoff" in text:
                hits.append(rel)
    assert hits == [], (
        "these files still point at a handoff template in this repo: " + repr(hits))
