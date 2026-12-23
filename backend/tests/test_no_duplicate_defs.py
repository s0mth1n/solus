"""No module defines one name twice, and no class does either.

IT WALKS tests/ AS WELL AS solus/ (main 12-17): a test file can define the
same test twice, Python binds the later one, the earlier stays in the file
looking alive, and pytest reports one test where the file has two. Found by
gate 2 in test_fixes.py (test_bare_resume_resumes_the_only_parked_task) with
nothing in the suite noticing, and the tests tree held two more when this was
extended. The same class arrives through a cherry-pick that re-applies a test
under a name another file already has, so a test body defined identically in
two files is refused too - helpers are not, because every test file keeping
its own `_app` is the normal shape of the tree, not a duplicate.

Two definitions of one name is silent: source order decides, the later one
wins, and the earlier one stays in the file looking alive. That is how index.py
carried a vector `search` shadowed by a recall `search` (so every hybrid call
raised TypeError and the row was closed on a test that could not pass) and a
document `status` shadowed by a recall `status` (so /docs vectors called the
recall view with a cfg and got AttributeError). Both were found by accident
while proving something else, which is why this walks the tree instead.

A property and its setter are the one intended pair: they share a name on
purpose and Python binds them to one attribute.
"""
import ast
import collections
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "stick")
TESTS = HERE

#: The duplicates that exist in the tests tree today, recorded when this guard
#: was extended to walk it (main 12-17). They are NOT waived for good: the
#: count is here so a guard cannot land on a tree that was quietly cleaned
#: first, which would leave nobody able to say how many there were. Delete an
#: entry when its duplicate is fixed, and never add one - a new duplicate is a
#: failure, which is the whole point of the guard.
KNOWN_TEST_DUPES = {
    ("tests/test_fixes.py",
     "test_identity_on_a_page_with_no_designator_is_airline_and_departure"): 2,
    ("tests/test_fixes.py",
     "test_a_page_with_no_designator_reads_its_rows_without_inventing_a_flight"): 2,
}


def _py_files(root):
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in sorted(files):
            if f.endswith(".py"):
                yield os.path.join(dirpath, f)


def _modules():
    yield from _py_files(PKG)


def _is_setter(fn, owner: str) -> bool:
    """@x.setter on a method whose name is x: the second half of a property."""
    for d in fn.decorator_list:
        if isinstance(d, ast.Attribute) and d.attr == "setter" \
                and getattr(d.value, "id", "") == fn.name:
            return True
    return False


def _is_property(fn) -> bool:
    for d in fn.decorator_list:
        if isinstance(d, ast.Name) and d.id in ("property", "cached_property"):
            return True
        if isinstance(d, ast.Attribute) and d.attr in ("setter", "getter"):
            return True
    return False


def _dupes(path: str):
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src, filename=path)
    out = []
    module_names = collections.Counter()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            module_names[node.name] += 1
    for name, n in module_names.items():
        if n > 1:
            out.append((os.path.relpath(path, os.path.join(HERE, "..")),
                        "module", name, n))
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        seen = collections.defaultdict(list)
        for sub in node.body:
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                seen[sub.name].append(sub)
        for name, defs in seen.items():
            if len(defs) == 1:
                continue
            # one property and one setter for it is the intended pair
            props = [d for d in defs if _is_property(d)]
            setters = [d for d in defs if _is_setter(d, node.name)]
            if len(defs) == 2 and props and setters:
                continue
            out.append((os.path.relpath(path, os.path.join(HERE, "..")),
                        node.name, name, len(defs)))
    return out


def _test_dupes(paths):
    """The same check over the tests tree, minus the recorded baseline."""
    hits = []
    for path in paths:
        for p, owner, name, n in _dupes(path):
            if owner == "module" and (p, name) in KNOWN_TEST_DUPES:
                continue
            hits.append((p, owner, name, n))
    return hits


def _test_bodies(path):
    """{name: body} for the module-level test functions in one file."""
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    return {n.name: ast.unparse(n) for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name.startswith("test_")}


def _reapplied(paths):
    """One test body defined under the same name in two files: a cherry-pick
    that re-applied a test the tree already had, or a copy that will drift.
    Helpers are excluded on purpose - a `_app` per test file is the normal
    shape of this tree - so this looks at test_* names and needs the body to
    be identical."""
    seen = collections.defaultdict(list)
    for path in paths:
        rel = os.path.relpath(path, os.path.join(HERE, ".."))
        for name, body in _test_bodies(path).items():
            seen[(name, body)].append(rel)
    return [(name, files) for (name, _body), files in seen.items()
            if len(files) > 1]


def test_no_module_or_class_defines_one_name_twice():
    hits = []
    for path in _modules():
        hits.extend(_dupes(path))
    hits.extend(_test_dupes(_py_files(TESTS)))
    assert not hits, (
        "these names are defined more than once, so the last definition wins "
        "and the others are dead code that still looks alive: "
        + "; ".join(f"{p} {owner}.{name} x{n}" for p, owner, name, n in hits)
        + ". Rename the one that lost, or delete it if it was a leftover, so "
          "the reachable function is the one the reader sees.")


def test_no_test_body_is_defined_under_one_name_in_two_files():
    hits = _reapplied(_py_files(TESTS))
    assert not hits, (
        "these tests are defined identically in more than one file, so one is "
        "a copy that will drift or a cherry-pick that re-applied a test the "
        "tree already had: "
        + "; ".join(f"{name} in {', '.join(files)}" for name, files in hits)
        + ". Keep the one that belongs to its file and delete the copy.")


def test_the_guard_catches_a_duplicate_inside_one_file(tmp_path):
    """The check the tests tree needed, proven on a fixture: two definitions of
    one name in one file, which pytest would report as a single test."""
    f = tmp_path / "test_double.py"
    f.write_text(
        "def test_one():\n    assert True\n\n\n"
        "def test_one():\n    assert True\n", encoding="utf-8")
    hits = _test_dupes([str(f)])
    assert [h[2] for h in hits] == ["test_one"], hits
    assert hits[0][3] == 2, hits


def test_the_guard_catches_a_test_reapplied_into_a_second_file(tmp_path):
    """The cherry-pick door: the same test body under the same name in two
    files, each of which looks fine on its own."""
    body = "def test_the_same_thing():\n    assert 1 + 1 == 2\n"
    a = tmp_path / "test_a.py"
    b = tmp_path / "test_b.py"
    a.write_text(body, encoding="utf-8")
    b.write_text(body, encoding="utf-8")
    hits = _reapplied([str(a), str(b)])
    assert [h[0] for h in hits] == ["test_the_same_thing"], hits
    # a helper with one name in both files is the normal shape, not a hit
    a.write_text("def _app():\n    return 1\n", encoding="utf-8")
    b.write_text("def _app():\n    return 1\n", encoding="utf-8")
    assert _reapplied([str(a), str(b)]) == []


def test_the_recorded_baseline_is_still_the_whole_truth():
    """Every entry in KNOWN_TEST_DUPES still has a duplicate, and the tree has
    no duplicate that is not in it - so the baseline can only shrink."""
    found = {(p, name) for path in _py_files(TESTS) for p, owner, name, n in _dupes(path)
             if owner == "module"}
    recorded = set(KNOWN_TEST_DUPES)
    assert found == recorded, (
        "the recorded baseline no longer matches the tree. Fixed: "
        f"{sorted(recorded - found)} - delete those entries. New: "
        f"{sorted(found - recorded)} - fix them, a new duplicate is a failure.")
