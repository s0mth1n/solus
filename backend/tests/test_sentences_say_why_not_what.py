"""No sentence a person reads is built from a Python class name.

The same rule as doctor.py, extended to the modules where an exception's class
name was still being pasted into something a person reads: a watch's audit
reason, a provider-state line, a shellrun verdict, a health result, a backup's
"it will not open (...)", a page's reason, a search note, and the tool results
in tools.py that the model relays (main 12-16). Each says what the exception
said instead, through the one solus/words.py helper.

WHAT THIS HOLDS, exactly:

  * a return, an assignment to an attribute (page.reason) or an append whose
    value is built from type(...).__name__ directly;
  * the same three shapes when the type name arrives through ONE plain local
    assignment in the same function - "err = f'{type(e).__name__}: {e}'" then
    "return ... + err". Three of those were live in tools.py while an earlier
    version of this file claimed to hold the rule, which is why it is named here
    and why the coverage sentence is written down rather than implied.

WHAT IT DOES NOT HOLD, so the next reader knows where to look rather than
trusting a total: a type name that reaches the sentence through a function call,
a dict value read back later, a store column, a second hop (a = f(x); b = a + y;
return b), or a name rebound in a loop. Those routes need a driven test; a
static walk cannot follow them, and this file does not pretend to.

The count of type names in solus/ is 162 and is not the measure. Most are trace
and log fields, which is where a class name belongs. The rule is narrower: a
class name must not reach a sentence a person reads.
"""

import ast
import pathlib

import pytest

from solus import words as words_mod

MODULES = ("research", "webread", "watch", "secrets", "shellrun", "health",
           "store", "tools")

#: the two returns allowed to carry a type name, both telling the model what
#: shape IT passed - feedback about its own call, not a class name for him.
ALLOWED_PHRASE = "not a list of rows"
ALLOWED_COUNT = 2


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


def _names_in(node) -> set:
    return {sub.id for sub in ast.walk(node) if isinstance(sub, ast.Name)}


def _functions(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def _offenders(src: str) -> tuple:
    """(bad, allowed): sentences carrying a class name, and the permitted two."""
    tree = ast.parse(src)
    bad, allowed = [], []
    for fn in _functions(tree):
        tainted = {}
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and node.value is not None \
                    and _has_type_name(node.value):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        tainted[t.id] = node.lineno
        for node in ast.walk(fn):
            hit = None
            if isinstance(node, ast.Return) and node.value is not None:
                hit = node
            elif isinstance(node, ast.Assign) and node.value is not None \
                    and any(isinstance(t, ast.Attribute) for t in node.targets):
                hit = node
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "append" and node.args:
                hit = node.args[0]
            if hit is None:
                continue
            direct = _has_type_name(hit)
            through_local = bool(_names_in(hit) & set(tainted))
            if not (direct or through_local):
                continue
            seg = ast.get_source_segment(src, hit) or ""
            if ALLOWED_PHRASE in seg:
                allowed.append(hit.lineno)
            elif through_local:
                names = sorted(_names_in(hit) & set(tainted))
                bad.append(f"line {hit.lineno} carries {names[0]!r}, set at "
                           f"line {tainted[names[0]]}")
            else:
                bad.append(f"line {hit.lineno}")
    return bad, allowed


@pytest.mark.parametrize("module", MODULES)
def test_no_sentence_in_the_module_is_built_from_a_type_name(module):
    bad, allowed = _offenders(_src(module))
    if allowed:
        assert len(allowed) == ALLOWED_COUNT, (
            f"{module}.py: the argument-shape allowance covers exactly "
            f"{ALLOWED_COUNT} returns, found {len(allowed)} at {allowed}")
    assert not bad, f"{module}.py: " + ", ".join(bad)


def test_the_words_helper_says_the_sentence_and_admits_when_there_is_none():
    assert words_mod.words(RuntimeError("the page timed out")) == \
        "the page timed out"
    assert words_mod.words(RuntimeError()) == "it did not say why"


def test_a_failed_access_record_says_what_the_store_said():
    """Driven, not static: the static walk only sees the shapes it names, so
    the sentence is checked where a worker reads it. The store's message is
    the useful part; the class name is machinery."""
    import asyncio

    from solus import tools

    class _Store:
        def access_missing(self, *a, **k):
            raise RuntimeError("database is locked")

    ctx = tools.ToolContext(cfg=None, store=_Store())
    out = asyncio.run(tools._need_access(
        {"kind": "login", "label": "bank", "scope": "read", "why": "to check"},
        ctx, app=None, tid=7))
    assert "database is locked" in out, out
    assert "RuntimeError" not in out, out
    assert "do not claim it was declared" in out, out


def test_a_failed_access_record_is_traced_as_well_as_said():
    """The class name belongs in the trace, not only in a sentence a worker
    relays: without it the failure leaves no record anywhere."""
    import asyncio

    from solus import tools

    class _Store:
        def access_missing(self, *a, **k):
            raise RuntimeError("database is locked")

    traced = []

    class _Ctx(tools.ToolContext):
        def trace(self, event, **kw):
            traced.append((event, kw))

    ctx = _Ctx(cfg=None, store=_Store())
    asyncio.run(tools._need_access(
        {"kind": "login", "label": "bank", "scope": "read", "why": "to check"},
        ctx, app=None, tid=7))
    assert traced and traced[0][0] == "access_missing_failed", traced
    assert traced[0][1]["err"] == "RuntimeError", traced
    assert "database is locked" in traced[0][1]["msg"], traced
