"""The tool contract survives a description pass; the prose is what changes.

WHY (12-17). The tool schemas are 13,035 characters of the front request, the
second biggest thing in it and the only large piece that can shrink without
costing capability - a description is instruction prose, and a shorter one
that still names the arguments costs nothing but tokens. But a schema is also
a contract: the required set, the enums and the types are what make the model
call the tool correctly, and a lost enum does not look like a broken schema.
It looks like the model being stupid.

So this pins the contract and nothing else: for every tool the front is
offered, the required list, every enum and every property type. Descriptions
are free to change and are deliberately not captured. A diff here means the
schema pass changed how a tool is called, and the commit has to say why.

Three entries added to the current contract are deliberate, not schema drift:
`fact_history` lets a front turn inspect the history behind a recalled fact,
`delegate_group` lets a plain turn start parallel work wherever it can
already start one task, and `mark_new_topic` (12-21, D of the no-commands
work) is how the front marks a change of subject in the one continuous chat
without a word typed - it takes one optional `subject` and nothing else. The
reasons are documented beside their schema and gate in `solus/tools.py`.
Revisit those decisions rather than blindly copying live output when this
fixture changes.
"""

import json
import pathlib

from solus import tools as T
from test_prompt_registry import _cfg

CONTRACT = (pathlib.Path(__file__).resolve().parent / "fixtures"
            / "tool_schema_contract.json")


def _contract():
    class C:
        is_worker = False
        enabled_toolsets = T.front_default_toolsets()
        disabled_toolsets = None
        offered = None
        toolset_ceiling = None
        read_only_task = False
        no_screen = False
        scheduled_reduced = False
        front_admin_gate = True

    C.cfg = _cfg()
    out = {}
    for t in T.filter_tools(T.FRONT_TOOLS, C()):
        fn = t["function"]
        props = fn.get("parameters", {}).get("properties", {}) or {}
        enums, types = {}, {}
        for k, v in sorted(props.items()):
            if isinstance(v, dict):
                if "enum" in v:
                    enums[k] = list(v["enum"])
                types[k] = v.get("type") or ""
        out[fn["name"]] = {
            "required": sorted(fn.get("parameters", {}).get("required",
                                                            []) or []),
            "enums": enums,
            "types": types,
        }
    return out


def test_every_front_schema_still_parses_and_carries_its_contract():
    want = json.loads(CONTRACT.read_text(encoding="utf-8"))
    got = _contract()
    assert set(got) == set(want), (
        "the set of tools the front is offered changed: added "
        f"{sorted(set(got) - set(want))}, gone {sorted(set(want) - set(got))}")
    for name in sorted(want):
        assert got[name] == want[name], (
            f"{name}'s contract changed. A shorter description is free; a "
            f"changed required set, enum or type is a tool that gets called "
            f"wrong.\n  was: {want[name]}\n  now: {got[name]}")


def test_a_shorter_description_does_not_touch_the_contract():
    """The other direction: prove the guard is about the contract and not the
    prose, by shortening a description and expecting it to stay green."""
    real = T.FRONT_TOOLS

    class Shorter(list):
        pass

    shortened = []
    for t in real:
        t = json.loads(json.dumps(t))
        fn = t["function"]
        if len(fn.get("description", "")) > 40:
            fn["description"] = fn["description"][:40]
        shortened.append(t)
    T.FRONT_TOOLS = Shorter(shortened)
    try:
        assert _contract() == json.loads(CONTRACT.read_text(encoding="utf-8"))
    finally:
        T.FRONT_TOOLS = real
