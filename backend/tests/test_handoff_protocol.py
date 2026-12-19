"""The issue handoff between the two agents is one protocol (12-19).

docs/HANDOFF.md says which label hands work to Claude and which hands it back,
and the issue template is what the other agent fills in. If the template's
label drifts from the doc's, issues land with a label nobody watches and the
handoff goes quiet with every check green, so the three are read together.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_the_template_files_the_label_the_doc_says_claude_watches():
    tpl = _read(".github/ISSUE_TEMPLATE/agent-handoff.md")
    front = tpl.split("---")[1]
    labels = re.search(r"^labels:\s*(.+)$", front, re.M).group(1)
    assert [x.strip() for x in labels.split(",")] == ["agent-handoff"]
    doc = _read("docs/HANDOFF.md")
    assert "`agent-handoff`: work for Claude" in doc
    assert "`agent-handoff-back`" in doc


def test_the_template_asks_for_one_ask_and_done_when_criteria():
    tpl = _read(".github/ISSUE_TEMPLATE/agent-handoff.md")
    assert "**Ask** (one thing)" in tpl
    assert "**Done when:**" in tpl
    assert "fails without the change" in tpl


def test_the_doc_names_the_template_and_the_refusals():
    doc = _read("docs/HANDOFF.md")
    assert ".github/ISSUE_TEMPLATE/agent-handoff.md" in doc
    for word in ("/opt/solus", "delivery sweep", "force-push"):
        assert word in doc, word
