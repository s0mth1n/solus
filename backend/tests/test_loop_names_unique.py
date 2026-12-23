"""Every loop is registered once, and every registered loop beats.

stick/loops.py had "selfmon" and "budget" defined twice, with different
labels and different stale limits. Python keeps the last key, so the first
pair never ran and its labels never appeared - a report about "selfmon"
could have been about the one that never runs, and nothing could tell which
(main 12-16).

The count is the point: if a name can appear twice, it will.
"""

import ast
import asyncio
from pathlib import Path

from stick import loops
from test_core import make_app, run

SRC = Path(loops.__file__)


def test_no_loop_name_is_defined_twice_in_the_registry():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    keys = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "LOOPS"
                for t in node.targets):
            assert isinstance(node.value, ast.Dict), "LOOPS is not a literal"
            for k in node.value.keys:
                assert isinstance(k, ast.Constant), "a computed key"
                keys.append(k.value)
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    assert not dupes, f"registered twice: {dupes}"
    # and the runtime dict is the same size as the literal, so nothing was
    # dropped between the source and the import
    assert len(loops.LOOPS) == len(keys), (len(loops.LOOPS), len(keys))


def test_every_wrapped_loop_beats_once_it_has_started(tmp_path):
    # the other half of the same invariant: a registered loop that never
    # beats is a loop nobody can tell from a dead one
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})

    async def go():
        started = []
        for name, spec in loops.LOOPS.items():
            if not spec.get("wrapped") or spec.get("started") is False:
                continue

            async def body():
                await asyncio.sleep(3600)
            t = asyncio.ensure_future(app._loop_supervisor(name, body))
            started.append(name)
            await asyncio.sleep(0)
            t.cancel()
        await asyncio.sleep(0.05)
        return started, dict(app.__dict__.get("_loop_beats") or {})

    try:
        started, beats = run(go())
    finally:
        srv.stop()
    missing = [n for n in started if n not in beats]
    assert not missing, f"registered but never beat: {missing}"
