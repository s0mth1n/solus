"""A fresh checkout can run the gate.

The verifier's clean clone hit this: scripts/regress_gate.py passes
--timeout 180 to pytest, pytest-timeout is in neither requirements file, and
on a fresh install pytest exits 2 on an unrecognised argument.  The gate could
not run the suite it exists to measure, on any machine that had not been
running for hours.  Same class as the gate that never read pytest's return
code: a setup that only works where someone already set it up.

Two checks: every third-party import in the tree is declared, and every
plugin flag the gate passes has its package declared and importable.
"""
import ast
import os
import re
import sys

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQ = ("requirements.txt", "requirements-dev.txt")

# module name -> package that provides it
ALIAS = {"yaml": "pyyaml", "fpdf": "fpdf2", "pytest_timeout": "pytest-timeout",
         "xdist": "pytest-xdist", "duckduckgo_search": "duckduckgo-search",
         "edge_tts": "edge-tts",
         # the module and the distribution do not share a spelling: the
         # optional semantic lane imports sqlite_vec and the commented line in
         # requirements.txt names sqlite-vec. Without this the gate reported a
         # fresh checkout as broken when the declaration was already there.
         "sqlite_vec": "sqlite-vec",
         # same spelling split: the local TTS engine imports sherpa_onnx and
         # the distribution is sherpa-onnx (stick/voice-replies, 12-16)
         "sherpa_onnx": "sherpa-onnx",
         # Pillow is the distribution and PIL is the module it provides
         # (stick/vision.py, stick/photo_pdf.py). The declaration was there;
         # the gate could not see it and called a fresh checkout broken.
         "PIL": "pillow",
         # the transliterator is declared as indic-transliteration while the
         # module is indic_transliteration (stick/translit.py)
         "indic_transliteration": "indic-transliteration"}

# the gate's flags that are only understood with a plugin installed
GATE_FLAGS = {"--timeout": "pytest-timeout", "-n": "pytest-xdist"}
# distribution name -> import name, where they differ
IMPORT_NAME = {"pytest-xdist": "xdist", "pytest-timeout": "pytest_timeout"}


def _requirements() -> set:
    """Every package named in either requirements file, comments included: a
    commented optional dependency is still a deliberate declaration."""
    names = set()
    for fn in REQ:
        path = os.path.join(BACKEND, fn)
        if not os.path.exists(path):
            continue
        for ln in open(path):
            ln = ln.split("#")[0].strip() if not ln.strip().startswith("#") \
                else ln.strip().lstrip("#").strip()
            m = re.match(r"([A-Za-z0-9_.\-]+)", ln or "")
            if m:
                names.add(_canon(m.group(1)))
    return names


def _canon(name: str) -> str:
    """A distribution name the way pip compares it (PEP 503): case and runs
    of - _ . do not matter. tree-sitter is declared and the module is
    tree_sitter; without this the gate called the declaration missing (12-19)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _local_names() -> set:
    """Every module the tree provides, so a local import is not a package.

    The repo-level scripts/ is part of it: tests/test_releases.py and
    test_release_gaps.py import release, which is scripts/release.py on this
    checkout (the deploy chain's own command), and walking only BACKEND made
    the gate call a file that is right there an undeclared dependency.
    """
    names = set()
    for dp, _dns, fns in os.walk(os.path.join(os.path.dirname(BACKEND),
                                             "scripts")):
        if "__pycache__" in dp:
            continue
        for f in fns:
            if f.endswith(".py"):
                names.add(f[:-3])
    for dp, dns, fns in os.walk(BACKEND):
        if any(part in dp for part in (".git", "node_modules", "__pycache__",
                                       "out", ".venv")):
            continue
        for d in dns:
            names.add(d)
        for f in fns:
            if f.endswith(".py"):
                names.add(f[:-3])
    return names


def _imports():
    for root in ("stick", "tests", "scripts"):
        for dp, _dns, fns in os.walk(os.path.join(BACKEND, root)):
            if "__pycache__" in dp:
                continue
            for fn in fns:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(dp, fn)
                try:
                    tree = ast.parse(open(path, encoding="utf-8",
                                          errors="ignore").read())
                except SyntaxError:
                    continue
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for a in node.names:
                            yield path, a.name.split(".")[0]
                    elif isinstance(node, ast.ImportFrom) and not node.level:
                        yield path, (node.module or "").split(".")[0]


def test_every_third_party_import_is_declared():
    declared = _requirements()
    local = _local_names()
    stdlib = set(sys.stdlib_module_names)
    missing = []
    for path, mod in _imports():
        if not mod or mod in stdlib or mod in local:
            continue
        pkg = ALIAS.get(mod, mod).lower()
        if _canon(pkg) in declared:
            continue
        missing.append(f"{os.path.relpath(path, BACKEND)} imports {mod}, "
                       f"no {pkg} in {' or '.join(REQ)}")
    assert not missing, "a fresh checkout cannot import these:\n" + "\n".join(
        sorted(set(missing)))


def test_gate_plugin_flags_are_declared_and_importable():
    src = open(os.path.join(BACKEND, "scripts", "regress_gate.py")).read()
    declared = _requirements()
    problems = []
    for flag, pkg in GATE_FLAGS.items():
        if flag not in src:
            continue
        if pkg not in declared:
            problems.append(f"the gate passes {flag} but {pkg} is not in "
                            f"{' or '.join(REQ)}: pytest exits 2 on a fresh "
                            "install")
        mod = IMPORT_NAME.get(pkg, pkg.replace("-", "_"))
        try:
            __import__(mod)
        except Exception as exc:                     # pragma: no cover
            problems.append(f"{pkg} is not importable here: {exc}")
    assert not problems, "\n".join(problems)
