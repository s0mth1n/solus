"""The issue handoff between the two agents is one protocol (12-19).

The protocol itself now lives in s0mth1n/solus-workflow (HANDOFF.md), which this
repo does not carry; what stays here is the issue template the other agent fills
in, and the pointer that tells a reader where the protocol went. If the
template's label drifts from what the workflow doc says, issues land with a
label nobody watches and the handoff goes quiet with every check green - so the
template and the pointer are read together here.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_the_template_files_the_handoff_label_and_points_at_the_protocol():
    tpl = _read(".github/ISSUE_TEMPLATE/agent-handoff.md")
    front = tpl.split("---")[1]
    labels = re.search(r"^labels:\s*(.+)$", front, re.M).group(1)
    assert [x.strip() for x in labels.split(",")] == ["agent-handoff"]
    # the protocol moved out of this repo; the template must say where it is
    assert "s0mth1n/solus-workflow" in tpl
    assert "HANDOFF.md" in tpl


def test_the_template_asks_for_one_ask_and_done_when_criteria():
    tpl = _read(".github/ISSUE_TEMPLATE/agent-handoff.md")
    assert "**Ask** (one thing)" in tpl
    assert "**Done when:**" in tpl
    assert "fails without the change" in tpl
