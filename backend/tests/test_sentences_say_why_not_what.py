"""No sentence a person reads is built from a Python class name.

The same rule as doctor.py and tools.py, extended to the modules where an
exception's class name was still being pasted into something a person reads: a
watch's audit reason, a provider-state line, a shellrun verdict, a health
result, a backup's "it will not open (...)", a page's reason, a search note
(main 12-16). Each says what the exception said instead, through the one
solus/words.py helper - one helper rather than a copy per module, because a
copy per file is how one of them quietly keeps the old shape.

The check is structural and holds every return in those modules, plus the two
shapes the return-only rule would miss: a page's reason attribute and a note
appended to a brief.
"""

import ast
import pathlib

import pytest

from solus import words as words_mod

MODULES = ("research", "webread", "watch", "secrets", "shellrun", "health",
           "store")


def _src(module: str) -> str:
    return (pathlib.Path(__file__).parent.parent / "solus"
            / f"{module}.py").read_text(encoding="utf-8")


def _has_type_name(node) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr == "__name__":
            base = sub.value
            if isinstance(base, ast.Call) and getattr(base.func, "id", "") == "type":
                return True
    return False


@pytest.mark.parametrize("module", MODULES)
def test_no_sentence_in_the_module_is_built_from_a_type_name(module):
    src = _src(module)
    tree = ast.parse(src)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and node.value is not None:
            if _has_type_name(node.value):
                bad.append(f"return at line {node.lineno}")
        elif isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Attribute) for t in node.targets) \
                    and _has_type_name(node.value):
                bad.append(f"attribute assignment at line {node.lineno}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "append" and node.args \
                and _has_type_name(node.args[0]):
            bad.append(f"append at line {node.lineno}")
    assert not bad, f"{module}.py: " + ", ".join(bad)


def test_the_words_helper_says_the_sentence_and_admits_when_there_is_none():
    assert words_mod.words(RuntimeError("the page timed out")) == \
        "the page timed out"
    assert words_mod.words(RuntimeError()) == "it did not say why"
