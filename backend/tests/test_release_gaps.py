"""A release regenerates the gap list in the same commit (12-16).

The list is generated from the markers in COMPARISON.md, and nothing in those
markers changes when a row lands, so the list drifts the moment a release ships
work that closed one. Regenerating it inside the release command is what stops
that without anyone having to remember.

The generator lives in backend/scripts/score_audit.py, which is on the gap-list
branch; this file is on the deploy chain with the release command. So the hook
has to do the honest thing on both: run it where it exists, and say it is not
there where it does not, rather than writing a list from nothing.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), "scripts"))

import pytest

import release


def test_it_runs_the_generator_where_the_generator_is(tmp_path, monkeypatch):
    audit = tmp_path / "score_audit.py"
    audit.write_text(
        "import sys\n"
        "args = sys.argv[1:]\n"
        "path = args[args.index('--gaps') + 1]\n"
        "open(path, 'w').write('# regenerated\\n')\n"
        "print('gap list: 23 gaps written to ' + path + ' (2 closed rows dropped)')\n")
    gap = tmp_path / "GAP-LIST.md"
    gap.write_text("# stale\n")
    monkeypatch.setattr(release, "AUDIT", str(audit))
    monkeypatch.setattr(release, "GAP_LIST", str(gap))
    line = release.regenerate_gap_list()
    assert "regenerated" in line
    assert "2 closed rows dropped" in line
    assert gap.read_text() == "# regenerated\n"


def test_a_failing_generator_does_not_leave_a_half_list(tmp_path, monkeypatch):
    audit = tmp_path / "score_audit.py"
    audit.write_text("import sys\nprint('closed file not usable', file=sys.stderr)"
                     "\nsys.exit(2)\n")
    gap = tmp_path / "GAP-LIST.md"
    gap.write_text("# stale, and still the old one\n")
    monkeypatch.setattr(release, "AUDIT", str(audit))
    monkeypatch.setattr(release, "GAP_LIST", str(gap))
    line = release.regenerate_gap_list()
    assert "NOT regenerated" in line
    assert "closed file not usable" in line
    # the old list is untouched, not truncated by a failed run
    assert gap.read_text() == "# stale, and still the old one\n"


def test_where_the_generator_is_not_in_the_tree_it_says_so(tmp_path,
                                                          monkeypatch):
    monkeypatch.setattr(release, "AUDIT", str(tmp_path / "nope.py"))
    line = release.regenerate_gap_list()
    assert "not regenerated" in line
    assert "score_audit.py" in line


def test_a_release_always_reports_what_happened_to_the_list(tmp_path,
                                                            monkeypatch):
    """A release cannot silently skip it: the line is printed either way."""
    monkeypatch.setattr(release, "ROOT", str(tmp_path))
    monkeypatch.setattr(release, "VERSION_FILE", str(tmp_path / "VERSION"))
    monkeypatch.setattr(release, "CHANGELOG", str(tmp_path / "CHANGELOG.md"))
    monkeypatch.setattr(release, "AUDIT", str(tmp_path / "nope.py"))
    (tmp_path / "VERSION").write_text("1.0.0\n")
    (tmp_path / "CHANGELOG.md").write_text(
        "# What changed\n\n## 1.0.1 - 2026-12-16\n\n**What changed**\n\n"
        "- a thing\n\n**What it means for him**\n\n- he gets it\n\n"
        "**What he has to do**\n\n- nothing\n")
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = release.main(["1.0.1"])
    assert rc == 0
    out = buf.getvalue()
    assert "released 1.0.1" in out
    assert "gap list" in out
    assert "docs/GAP-LIST.md" in out
