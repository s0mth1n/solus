"""A test stubs a module function through monkeypatch, or it does not stub it.

main 12-17: tests/test_boot_notice_once.py did `_doctor.doctor = lambda a: ...`
with no restore, so every later file in the same process called the stub and
tests/test_confinement_report.py's sandbox row failed in a batch while passing
alone. The same shape produced a second defect the same hour: two
`pytest_configure` definitions in tests/conftest.py, where the second replaced
the first and a counter silently stopped counting. Both are "the thing the next
file sees is not the thing it thinks it is", so this guard covers the class:
an assignment to a module attribute inside a test file.

What is allowed, and why:
  - a restore: `_doctor.doctor = _real_doctor`, because the right-hand side is
    a saved name (it starts with an underscore). That is the fix, not the bug.
  - the entries in ALLOWED, each with the reason it cannot use monkeypatch.
    An entry that no longer matches anything fails this test too, so the list
    cannot rot into decoration.

BEFORE YOU FIX WHAT THIS NAMES, LOOK FOR A NEIGHBOUR (12-19). Seven lanes fixed
this same failure on the same night, each in its own branch, because the check
names the file and the exact lines and nothing else - so the fix looks local and
nobody looks sideways. It is not local: the same two lines are the whole
repair, and the first PR to touch them fixes it for every branch. Search open
pull requests for the file and line this failure printed before you change it;
if one is already there, wait for it or rebase onto it rather than adding the
eighth copy.
"""
import ast
import importlib.util
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# (file, attribute) -> why a bare assignment is the only way there
ALLOWED = {
    ("conftest.py", "_t.run_tool"):
        "the counter wrapper is installed once per process in "
        "pytest_configure, on purpose; there is no test to restore it after",
    ("conftest.py", "_t._reach_counted"):
        "the flag that keeps the wrapper from being installed twice; it must "
        "outlive every test, which is the opposite of what monkeypatch does",
                        }


def _is_module(pkg: str, name: str) -> bool:
    """Is pkg.name a module, decided from the tree and not from sys.modules.

    It used to be importlib.util.find_spec(f"{pkg}.{name}"), which reads the
    module state of THIS process: a fake in sys.modules makes find_spec raise
    ValueError, the name is then not counted as a module, and the guard stops
    seeing the two conftest.py entries it allows - so the guard failed with
    "ALLOWED entries that no longer match anything" depending on which file
    ran before it (12-19). What the guard is asking is a question about the
    source tree, so it asks the tree: a file pkg/name.py or a package
    directory pkg/name/ beside it. No import, no cache, nothing to leak.
    """
    try:
        spec = importlib.util.find_spec(pkg)
    except (ImportError, ValueError, ModuleNotFoundError):
        return False
    for d in list(getattr(spec, "submodule_search_locations", None) or ()):
        if os.path.isfile(os.path.join(d, name + ".py")):
            return True
        if os.path.isdir(os.path.join(d, name)):
            return True
    return False


def _module_names(tree) -> set:
    """The names in this file that are bound to MODULES, not to objects.

    `import stick.doctor as _d` binds a module. `from stick import doctor as
    _doctor` binds a module when stick.doctor is one. `from stick.config
    import Provider` binds a class, and `p = app.llm.cfg.providers[0]` binds a
    Provider object - assigning `p.cooldown_429` is not a module stub and
    flagging it made this guard lie about three non-bugs on its first run
    (main 12-17). So a `from pkg import name` is resolved against the package
    and only counts when pkg.name really is a module."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:            # always modules
                out.add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue                     # a relative import: not resolved here
            for a in node.names:
                if a.name == "*":
                    continue
                alias = a.asname or a.name
                if _is_module(node.module, a.name):
                    out.add(alias)
    return out


def _restored_in_file(tree) -> set:
    """The module attributes this FILE saves and puts back.

    `_real = shellrun.run` in one place and `shellrun.run = _real` in a finally
    somewhere else is a correct pattern, and a guard that only looks inside one
    function calls the second half a stub (it did, for test_fixes.py:5438 on its
    first run). So the save is looked for in the whole file."""
    # a name can be reused for different saves in one file (`real` five times
    # over), so this is a set per name, not one value per name
    saved_from = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        tgt, val = node.targets[0], node.value
        if isinstance(tgt, ast.Name) and isinstance(val, ast.Attribute) \
                and isinstance(val.value, ast.Name):
            saved_from.setdefault(tgt.id, set()).add(
                (val.value.id, val.attr))
        # `cards, real_run = [], shellrun.run` saves it too, and a guard that
        # only reads simple targets called that restore a stub
        elif isinstance(tgt, (ast.Tuple, ast.List)) \
                and isinstance(val, (ast.Tuple, ast.List)) \
                and len(tgt.elts) == len(val.elts):
            for t_el, v_el in zip(tgt.elts, val.elts):
                if isinstance(t_el, ast.Name) and isinstance(v_el, ast.Attribute) \
                        and isinstance(v_el.value, ast.Name):
                    saved_from.setdefault(t_el.id, set()).add(
                        (v_el.value.id, v_el.attr))
    out = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        tgt, val = node.targets[0], node.value
        if isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name) \
                and isinstance(val, ast.Name) \
                and (tgt.value.id, tgt.attr) in saved_from.get(val.id, ()):
            out.add((tgt.value.id, tgt.attr))
    return out


def _offenders(path: str) -> list:
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    mods = _module_names(tree)
    allowed_here = _restored_in_file(tree)
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        tgt = node.targets[0]
        if not (isinstance(tgt, ast.Attribute)
                and isinstance(tgt.value, ast.Name)):
            continue
        if tgt.value.id not in mods:
            continue                      # an object's attribute, not a module's
        if not tgt.value.id[:1].islower() and not tgt.value.id.startswith("_"):
            continue                      # an imported class, not a module
        if (tgt.value.id, tgt.attr) in allowed_here:
            continue                      # saved and put back in the same scope
        bad.append((os.path.basename(path), f"{tgt.value.id}.{tgt.attr}",
                    node.lineno))
    return bad


def test_no_test_stubs_a_module_function_by_assignment():
    found, used = [], set()
    for name in sorted(os.listdir(HERE)):
        if not ((name.startswith("test_") or name == "conftest.py")
                and name.endswith(".py")):
            continue
        for base, attr, line in _offenders(os.path.join(HERE, name)):
            if (base, attr) in ALLOWED:
                used.add((base, attr))
                continue
            found.append(f"tests/{base}:{line} assigns {attr}")
    assert not found, (
        "a test stubs a module function by assignment, which leaks into every "
        "file that runs after it; use monkeypatch.setattr:\n  "
        + "\n  ".join(found))
    stale = set(ALLOWED) - used
    assert not stale, (
        "ALLOWED entries that no longer match anything (remove them, or the "
        f"list stops meaning what it says): {sorted(stale)}")
