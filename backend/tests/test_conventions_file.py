import os

import pytest

from solus import conventions as cv
from solus import conventionsfile as cf

GOOD = '''import os
import subprocess


def build(path):
    """Make the folder."""
    os.makedirs(path, exist_ok=True)
    return subprocess.run(["ls"], capture_output=True, timeout=5)
'''

BAD = '''import os


def build(path):
    os.makedirs(path)
    return path
'''


def _tree(tmp_path, files: dict) -> str:
    root = str(tmp_path / "repo")
    for name, text in files.items():
        p = os.path.join(root, name)
        os.makedirs(os.path.dirname(p) or root, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    return root


def test_a_practice_the_code_follows_becomes_a_rule_with_its_count(tmp_path):
    root = _tree(tmp_path, {"a.py": GOOD, "b.py": GOOD, "c.py": GOOD})
    got = cf.derive(root)
    rules = {r["rule"]: r for r in got["rules"]}
    key = "`os.makedirs(` with `exist_ok`"
    assert key in rules
    assert rules[key]["good"] == 3 and rules[key]["total"] == 3


def test_the_count_is_in_the_file(tmp_path):
    root = _tree(tmp_path, {"a.py": GOOD, "b.py": GOOD})
    got = cf.derive(root)
    assert "2 of 2 places" in got["text"]


def test_a_practice_broken_in_a_few_places_names_the_exceptions(tmp_path):
    root = _tree(tmp_path, {"a.py": GOOD, "b.py": GOOD, "c.py": GOOD,
                            "d.py": GOOD, "e.py": BAD})
    got = cf.derive(root)
    rule = [r for r in got["rules"]
            if r["rule"].startswith("`os.makedirs(")][0]
    assert rule["share"] < 1.0
    assert rule["exception_count"] == 1
    assert "e.py:5" in got["text"] or "e.py" in got["text"]


def test_a_practice_nobody_follows_is_not_written_as_a_rule(tmp_path):
    root = _tree(tmp_path, {"a.py": BAD, "b.py": BAD, "c.py": BAD})
    got = cf.derive(root)
    assert all(not r["rule"].startswith("`os.makedirs(")
               for r in got["rules"])
    assert any(r["rule"].startswith("`os.makedirs(")
               for r in got["not_rules"])


def test_nothing_is_written_without_evidence(tmp_path):
    root = _tree(tmp_path, {"a.py": "x = 1\n"})
    got = cf.derive(root)
    for r in got["rules"]:
        assert r["total"] > 0


def test_the_file_says_it_is_a_proposal(tmp_path):
    root = _tree(tmp_path, {"a.py": GOOD})
    got = cf.derive(root)
    assert got["text"].startswith("# CONVENTIONS (proposal)")
    assert "PROPOSAL, not his decision" in got["text"]
    assert "read off the code" in got["text"]


def test_suggestions_are_separate_and_marked_as_mine(tmp_path):
    root = _tree(tmp_path, {"a.py": GOOD})
    text = cf.derive(root)["text"]
    assert "## My suggestions (mine, not derived from the code)" in text
    assert "it is a suggestion and not a rule" in text
    # and the suggestion is not in the derived rules
    assert "Add a test for every module" not in text.split(
        "## What the code already does")[1].split("## My suggestions")[0]


def test_every_rule_is_one_line_with_a_reason(tmp_path):
    root = _tree(tmp_path, {"a.py": GOOD})
    got = cf.derive(root)
    body = got["text"].split("## What the code already does")[1]
    body = body.split("## Exceptions")[0]
    for line in body.splitlines():
        if not line.startswith("- "):
            continue
        assert line.count("\n") == 0
        assert "because" in line or "so it is not a rule yet" in line


def test_it_will_not_overwrite_an_existing_file(tmp_path):
    root = _tree(tmp_path, {"a.py": GOOD,
                            "CONVENTIONS.md": "- Never `print(`\n"})
    with pytest.raises(FileExistsError) as e:
        cf.write(root)
    assert "will not overwrite" in str(e.value)
    assert open(os.path.join(root, "CONVENTIONS.md"),
                encoding="utf-8").read() == "- Never `print(`\n"


def test_the_written_file_is_read_by_the_conventions_checker(tmp_path):
    """The proposal has to be something the checker can actually use."""
    root = _tree(tmp_path, {"a.py": GOOD, "b.py": GOOD, "c.py": GOOD,
                            "d.py": GOOD, "bad.py": BAD})
    cf.write(root)
    got = cv.check(root)
    assert got["checks"], "the written file produced no readable rules"
    assert got["findings"], "the written file found no violations"


def test_the_tool_is_registered_and_writes_only_the_one_file(tmp_path):
    from solus import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"propose_conventions": _propose_conventions' in src
    root = _tree(tmp_path, {"a.py": GOOD})
    before = sorted(os.listdir(root))
    cf.write(root)
    after = sorted(os.listdir(root))
    assert after == sorted(before + ["CONVENTIONS.md"])
