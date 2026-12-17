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
"""
import ast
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
    # FOUND BY THIS GUARD ON ITS FIRST RUN, NOT YET FIXED (12-17). Each of
    # these is the same defect as test_boot_notice_once's doctor stub, and
    # each is a separate fix. They are listed rather than ignored so the guard
    # names them instead of pretending the suite is clean.
    ("test_fixes.py", "_T._page_text_get"):
        "five sites assign it with no restore; to be fixed",
    ("test_fixes.py", "_T._fetched_urls"):
        "five sites assign it with no restore; to be fixed",
    ("test_fixes.py", "p.cooldown_429"):
        "assigns a module-level field with no restore; to be fixed",
    ("test_fixes.py", "c.task_id"):
        "assigns a module-level field with no restore; to be fixed",
    ("test_docs_create.py", "gauth._token"):
        "assigns the module's token cache with no restore; to be fixed",
    ("test_drive_upload.py", "gauth._token"):
        "assigns the module's token cache with no restore; to be fixed",
    ("test_sheet_create.py", "gauth._token"):
        "assigns the module's token cache with no restore; to be fixed",
    ("test_fixes.py", "shellrun.run"):
        "assigns the shell runner with no restore; to be fixed",
    ("test_fixes.py", "p.context"):
        "assigns a module-level field with no restore; to be fixed",
    ("test_second_factor.py", "shellrun.run"):
        "assigns the shell runner with no restore; to be fixed",
    ("test_side_chats.py", "tools._battery"):
        "assigns the battery reader with no restore; to be fixed",
}


def _module_names(tree) -> set:
    """The names bound to modules at import time: `import solus.doctor as _d`,
    `from solus import doctor as _doctor`, `import os`."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.add((a.asname or a.name.split(".")[0]))
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                out.add(a.asname or a.name)
    return out


def _scope_pairs(fn) -> set:
    """The module attributes a function saves and puts back.

    `_real = _doctor.doctor` ... `_doctor.doctor = _real` is the fix, not the
    bug, and it reads as two assignments to the same attribute. So: a target
    written twice in one function, once from a name the function bound itself,
    is a save-and-restore pair and both halves are allowed."""
    # a name is a SAVED name only when it was assigned from the module
    # attribute itself: `_real = _doctor.doctor`. A local `def _get` assigned
    # onto the module is a stub, not a restore.
    saved_from = {}
    for node in ast.walk(fn):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        tgt, val = node.targets[0], node.value
        if isinstance(tgt, ast.Name) and isinstance(val, ast.Attribute) \
                and isinstance(val.value, ast.Name):
            saved_from[tgt.id] = (val.value.id, val.attr)
    targets = {}
    for node in ast.walk(fn):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        tgt = node.targets[0]
        if isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name):
            key = (tgt.value.id, tgt.attr)
            targets.setdefault(key, []).append(node.value)
    out = set()
    for key, rhs_list in targets.items():
        restored = any(isinstance(r, ast.Name) and saved_from.get(r.id) == key
                       for r in rhs_list)
        if restored and len(rhs_list) > 1:
            out.add(key)
    return out


def _offenders(path: str) -> list:
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    mods = _module_names(tree)
    allowed_here = set()
    scopes = [tree] + [n for n in ast.walk(tree)
                       if isinstance(n, (ast.FunctionDef,
                                          ast.AsyncFunctionDef))]
    for sc in scopes:
        allowed_here |= _scope_pairs(sc)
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
