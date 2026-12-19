"""docs/CAPABILITIES.md stays complete: every module in backend/solus/ is
either named by a capability line or listed as plumbing, and the doc names
nothing that is gone.

test_readme.py already proves each marker resolves. This is the other half:
a feature that lands without a line in the doc fails here, so the list of
what Solus can do does not quietly fall behind the code.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
PKG = os.path.join(ROOT, "backend", "solus")
CAPS = os.path.join(ROOT, "docs", "CAPABILITIES.md")

CHECK = re.compile(r"<!--\s*check:\s*solus\.(?P<mod>[a-z0-9_]+)")


def _doc():
    with open(CAPS, encoding="utf-8") as f:
        return f.read()


def _modules():
    """Every importable module directly under solus/: a .py file, or a
    directory with an __init__.py."""
    out = set()
    for name in os.listdir(PKG):
        path = os.path.join(PKG, name)
        if name.endswith(".py"):
            out.add(name[:-3])
        elif os.path.isfile(os.path.join(path, "__init__.py")):
            out.add(name)
    return out


def _section(text, heading):
    m = re.search(r"^## " + re.escape(heading) + r"\s*$(?P<body>.*?)(?=^## |\Z)",
                  text, re.M | re.S)
    assert m, f"CAPABILITIES.md has no '## {heading}' section"
    return m.group("body")


def _named(text):
    return {m.group("mod") for line in text.splitlines()
            if line.startswith("| ") for m in CHECK.finditer(line)}


def _internal(text):
    return set(re.findall(r"`([A-Za-z0-9_]+)`",
                          _section(text, "Internal modules")))


def test_every_module_has_a_line_or_is_listed_as_plumbing():
    text = _doc()
    missing = _modules() - _named(text) - _internal(text)
    assert not missing, (
        "modules with no line in docs/CAPABILITIES.md: "
        f"{sorted(missing)}. Add a capability row that names the module "
        "(or, if it is plumbing, add it to '## Internal modules').")


def test_the_plumbing_list_names_only_real_modules():
    text = _doc()
    gone = _internal(text) - _modules()
    assert not gone, f"Internal modules lists modules that are gone: {sorted(gone)}"


def test_plumbing_is_not_also_a_capability():
    text = _doc()
    both = _internal(text) & _named(text)
    assert not both, f"listed as plumbing and as a capability: {sorted(both)}"


def test_capability_ids_are_unique():
    ids = []
    for line in _doc().splitlines():
        if not line.startswith("| "):
            continue
        first = line.strip("| ").split("|")[0].strip()
        if first and first != "id" and not set(first) <= set("-: "):
            ids.append(first)
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    assert not dupes, f"capability ids used twice: {dupes}"
