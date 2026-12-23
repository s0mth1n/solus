import os

from stick import conventions as cv

CONV = '''# Conventions

- Never `except Exception:` without a comment on the line above
- Never `os.makedirs(` without `exist_ok`
- Always `timeout=` in a `subprocess.run(`
- Keep functions short and readable
'''


def _tree(tmp_path, files: dict) -> str:
    root = str(tmp_path / "repo")
    for name, text in files.items():
        p = os.path.join(root, name)
        os.makedirs(os.path.dirname(p) or root, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    return root


CODE = '''import os
import subprocess


def build(path):
    os.makedirs(path)
    return subprocess.run(["ls"], capture_output=True)
'''


def test_the_rules_come_from_the_repo_document(tmp_path):
    root = _tree(tmp_path, {"CONVENTIONS.md": CONV, "a.py": CODE})
    got = cv.rules(root)
    # two of the four lines become checks; the other two are prose it will
    # not guess at (one needs "a comment on the line above")
    assert len(got["checks"]) == 2
    tokens = [c["token"] for c in got["checks"]]
    assert "os.makedirs(" in tokens
    assert "subprocess.run(" in tokens


def test_adding_a_rule_to_the_document_adds_a_check(tmp_path):
    root = _tree(tmp_path, {"CONVENTIONS.md": CONV, "a.py": CODE})
    before = len(cv.rules(root)["checks"])
    with open(os.path.join(root, "CONVENTIONS.md"), "a",
              encoding="utf-8") as fh:
        fh.write("- Never `print(` in library code\n")
    after = len(cv.rules(root)["checks"])
    assert after == before + 1
    assert cv.check(root)["findings"]


def test_a_violation_names_the_rule_and_where_it_is_written(tmp_path):
    root = _tree(tmp_path, {"CONVENTIONS.md": CONV, "a.py": CODE})
    got = cv.check(root)
    assert got["findings"]
    f = [x for x in got["findings"] if "makedirs" in x["cost"]][0]
    assert f["line"] == 6
    assert "CONVENTIONS.md:4" == f["where"]
    assert "this repo's own rules" in f["cost"]
    assert "CONVENTIONS.md:4" in got["text"]


def test_the_count_of_violations_is_reported(tmp_path):
    root = _tree(tmp_path, {"CONVENTIONS.md": CONV, "a.py": CODE,
                            "b.py": "import os\nos.makedirs('x')\n"})
    got = cv.check(root)
    makedirs = [f for f in got["findings"] if "makedirs" in f["cost"]]
    assert len(makedirs) == 2
    assert "2 places" in got["text"]


def test_a_rule_it_cannot_read_is_not_enforced_and_is_named(tmp_path):
    root = _tree(tmp_path, {"CONVENTIONS.md": CONV, "a.py": CODE})
    got = cv.check(root)
    skipped = [s[0] for s in got["skipped"]]
    assert skipped, "nothing was reported as unreadable"
    assert any("comment on the line above" in s for s in skipped)
    assert "did not enforce" in got["text"]
    assert "no code token I can test" in got["text"]


def test_a_repo_with_no_written_rules_says_so(tmp_path):
    root = _tree(tmp_path, {"a.py": CODE})
    got = cv.check(root)
    assert got["findings"] == []
    assert "does not write its rules down" in got["text"]
    assert "not invented" in got["text"]


def test_a_clean_repo_says_the_code_follows_the_rules(tmp_path):
    root = _tree(tmp_path, {"CONVENTIONS.md": CONV,
                            "a.py": "import os\n\n\ndef f(p):\n"
                                    "    os.makedirs(p, exist_ok=True)\n"})
    got = cv.check(root)
    assert got["findings"] == []
    assert "follows every rule I could read" in got["text"]


def test_a_convention_finding_does_not_duplicate_a_review_finding(tmp_path):
    review_hits = [{"class": "resource leak", "path": "/r/a.py", "line": 6,
                    "severity": "medium", "cost": "x"}]
    conv_hits = [{"class": "convention", "path": "/r/a.py", "line": 6,
                  "severity": "medium", "cost": "y"},
                 {"class": "convention", "path": "/r/a.py", "line": 9,
                  "severity": "medium", "cost": "z"}]
    merged = cv.merge(review_hits, conv_hits)
    assert [f["line"] for f in merged] == [6, 9]
    assert merged[0]["class"] == "resource leak"     # the review one wins


def test_the_tool_is_registered_and_read_only():
    from stick import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"review_conventions": _review_conventions' in src
    body = open(cv.__file__, encoding="utf-8").read()
    assert "import subprocess" not in body
    assert ", \"w\"" not in body
