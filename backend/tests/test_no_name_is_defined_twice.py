"""No module binds a module-level name twice (issue #267's cause).

agent.py defined `_CLAUSE_SPLIT` once for the job guard and once for the fact
splitter. The second replaced the first at import, so the guard cut sentences
on "and" and ";" only, a denial in one sentence covered every claim after it in
the same answer, and the live retry reached him with the guard firing on
something else in the same turn. Nothing in a diff shows that: the module
imports cleanly, the tests around the name pass, and every reader of the name
gets the other object.

This is that scan, as a check that runs by itself. `scripts/unique_names.py`
holds the rule; these tests hold it to the tree and to its own controls.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent          # backend/
sys.path.insert(0, str(HERE / "scripts"))

import unique_names  # noqa: E402


def test_no_module_binds_a_name_twice():
    """The tree. Reds today on the pre-fix `agent.py`, which binds
    `_CLAUSE_SPLIT` at two module-level lines."""
    found = unique_names.scan()
    assert not found, "\n".join(
        "%s: %s at lines %s"
        % (path, name, ", ".join(str(n) for n in lines))
        for path, dups in found for name, lines in sorted(dups.items()))


def test_the_scan_catches_a_duplicate(tmp_path):
    """A guard that scans nothing passes everything: this one has to name the
    repeat, and the name, and both lines."""
    mod = tmp_path / "m.py"
    mod.write_text(
        "LIMIT = 1\n"
        "\n"
        "def once():\n"
        "    return LIMIT\n"
        "\n"
        "LIMIT = 2\n"
        "\n"
        "def once():\n"
        "    return LIMIT\n",
        encoding="utf-8")
    got = unique_names.duplicates(str(mod))
    assert set(got) == {"LIMIT", "once"}, got
    assert got["LIMIT"] == [1, 6], got
    assert got["once"] == [3, 8], got


def test_a_conditional_definition_is_not_a_duplicate(tmp_path):
    """The control. A platform fallback defines one name in two branches and
    is not a shadow; a check that flags it is a check everyone turns off."""
    mod = tmp_path / "m.py"
    mod.write_text(
        "try:\n"
        "    import fastjson as reader\n"
        "except ImportError:\n"
        "    reader = None\n"
        "\n"
        "if reader is None:\n"
        "    reader = 'plain'\n",
        encoding="utf-8")
    assert unique_names.duplicates(str(mod)) == {}


def test_a_file_argument_scans_that_file(tmp_path, capsys):
    """Handed a file, the scan reads it - not a folder with nothing in it.
    The review hit exactly this: main's agent.py was passed, no module was
    scanned, and the check printed a clean result with exit 0."""
    mod = tmp_path / "m.py"
    mod.write_text("LIMIT = 1\nLIMIT = 2\n", encoding="utf-8")
    assert unique_names.main([str(mod)]) == 1
    out = capsys.readouterr().out
    assert "LIMIT is defined at lines 1, 2" in out, out


def test_a_path_that_is_not_there_is_an_error(tmp_path, capsys):
    missing = tmp_path / "nope.py"
    assert unique_names.main([str(missing)]) == 2
    assert "no such file or folder" in capsys.readouterr().err


def test_a_scan_that_covers_nothing_is_not_clean(tmp_path, capsys):
    """An empty folder is no result, not a clean one."""
    empty = tmp_path / "empty"
    empty.mkdir()
    assert unique_names.main([str(empty)]) == 2
    assert "scanned no modules" in capsys.readouterr().err


def test_a_duplicate_in_a_test_module_is_found(tmp_path):
    """tests/ is scanned: a test defined twice is a test that never runs."""
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "t.py").write_text(
        "def test_a():\n    assert True\n\n"
        "def test_a():\n    assert True\n", encoding="utf-8")
    found = unique_names.scan(str(tmp_path))
    assert [p for p, _d in found] == [str(tests / "t.py")], found
