"""The registry is written sorted by name, so two lanes stop colliding in it.

WHY THIS EXISTS (12-17): every lane that adds an entry appends it at the end of
the same JSON array, so two lanes touching backend/scripts/canfail_registry.json
in one night conflict every time - six times in one evening. The union-by-name
resolution is safe and I used it six times, but a sort removes the collision
instead of resolving it: with the array in name order, an entry added on one
branch sits where an entry added on another only when the two names match.

The sort must be a permutation and nothing else, so this pins the property that
matters rather than the ordering of any particular file: same entries, same
count, sorted by name, and a second run changes nothing. It also pins the
refusal, because a registry that quietly drops a pin is the defect the registry
exists to catch.
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "scripts", "canfail.py")
REAL = os.path.join(HERE, "scripts", "canfail_registry.json")


def _run(reg):
    return subprocess.run(
        [sys.executable, SCRIPT, "--sort-registry", "--registry", reg],
        capture_output=True, text=True, timeout=60)


def _entries(path):
    return json.load(open(path, encoding="utf-8"))


def test_sorting_permutes_the_entries_and_nothing_else(tmp_path):
    original = _entries(REAL)
    assert len(original) > 5, "the registry should have real entries"
    reg = str(tmp_path / "reg.json")
    # a deterministic mess: reversed order, which is not name order
    with open(reg, "w", encoding="utf-8") as f:
        json.dump(list(reversed(original)), f, indent=1)

    ran = _run(reg)
    assert ran.returncode == 0, ran.stdout + ran.stderr

    after = _entries(reg)
    assert len(after) == len(original), "the sort dropped or added an entry"
    assert (sorted(e["name"] for e in after)
            == sorted(e["name"] for e in original)), "the set of names changed"
    names = [e["name"].lower() for e in after]
    assert names == sorted(names), "the file is not in name order"


def test_a_second_run_changes_nothing(tmp_path):
    reg = str(tmp_path / "reg.json")
    with open(reg, "w", encoding="utf-8") as f:
        json.dump(list(reversed(_entries(REAL))), f, indent=1)
    assert _run(reg).returncode == 0
    once = open(reg, encoding="utf-8").read()
    assert _run(reg).returncode == 0
    assert open(reg, encoding="utf-8").read() == once, (
        "sorting a sorted registry rewrote it, so the sort is not deterministic")


def test_an_empty_registry_is_refused_rather_than_written(tmp_path):
    reg = str(tmp_path / "reg.json")
    with open(reg, "w", encoding="utf-8") as f:
        f.write("[]")
    ran = _run(reg)
    assert ran.returncode != 0, "an empty registry must be refused"
    assert "refusing to sort an empty registry" in ran.stderr, ran.stderr
    assert open(reg, encoding="utf-8").read() == "[]", (
        "the refusal still wrote the file")
