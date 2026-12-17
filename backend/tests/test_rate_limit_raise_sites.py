"""Every `raise _RateLimited(` must carry the provider's sentence.

The three sites live in three different functions - the JSON path, the
compatible 429 and the SSE reader - so nothing that runs can see them together.
Reading the diff twice missed the third (gate 7 found it by reading the file),
and the consequence is a sentence with less in it than the code knew: "429 for
60s" where the provider said "slow down, upstream is saturated".

So this walks the source instead of the runtime. A fourth site added tomorrow
fails here rather than in a reader's hands.
"""

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1] / "solus"


def _raises():
    """(file, line, keyword names) for every `raise _RateLimited(...)`."""
    out = []
    for path in sorted(ROOT.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Raise) or node.exc is None:
                continue
            call = node.exc
            if not isinstance(call, ast.Call):
                continue
            fn = call.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if name != "_RateLimited":
                continue
            out.append((path.name, call.lineno,
                        {k.arg for k in call.keywords if k.arg}))
    return out


def test_every_rate_limit_raise_carries_the_providers_message():
    calls = _raises()
    assert calls, ("the walk found no raise _RateLimited in solus/: the class "
                   "or the walk has been renamed, and this test now proves "
                   "nothing")
    missing = [(f, line) for f, line, kw in calls if "message" not in kw]
    assert not missing, (
        "a raise _RateLimited without message= drops the provider's own words, "
        f"so the reason a reader gets is '429 for Ns' with no cause: {missing}")
