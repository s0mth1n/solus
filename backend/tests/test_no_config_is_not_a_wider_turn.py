"""A context with no config is not a wider turn (12-18).

The admin gate was read as `getattr(ctx, "front_admin_gate", False)`, so the
flag's absence meant OPEN: a context built with no config at all - the turn
that knows least about what it may do - was offered every FRONT_ADMIN tool.
The default is now closed. The worker carve-out that makes the closed default
safe is pinned here too, because device_status is a worker tool that sits in
FRONT_ADMIN for the front's byte budget and a worker's catalog must keep it.

The size assertion is the same hole counted in bytes: with the gate open the
schema measured 20586 bytes and 47 tools against 14467 and 35 on a closed
front turn, so "the largest possible schema" was the one nobody configured.
Failing closed has to make those two the SAME schema, not merely a smaller
one - a schema that is closed by a different rule than the front turn's is a
second rule, which is what row 61 exists to prevent.

The existing ceiling test cannot see any of this: its helper sets the flag
itself, so it measures the closed turn no matter what the default is.
"""
import json
from types import SimpleNamespace

from stick import tools

#: FRONT_ADMIN names a front schema can carry at all. A name in the block and
#: not in FRONT_TOOLS can never appear on a front turn however the gate reads;
#: fact_history was the last such name and left the block on 12-18.
ON_THE_FRONT = frozenset(tools.FRONT_ADMIN
                         & {t["function"]["name"] for t in tools.FRONT_TOOLS})


def bare(**kw):
    """A context with nothing on it but what the caller names: no config, no
    flag, no catalog. This is the shape every path that forgot to say what
    the turn may do ends up with."""
    c = SimpleNamespace(cfg=None, enabled_toolsets=tools.front_default_toolsets())
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def names(c):
    return {t["function"]["name"] for t in tools.filter_tools(tools.FRONT_TOOLS, c)}


def test_a_context_with_no_config_gets_no_admin_tools():
    """No config, no flag: the admin block is closed, on the schema and at
    the door. Every one of the twelve is asserted, not a sample.

    delegate_group is the one name the door answers whatever the schema says
    (tools.FRONT_DISPATCH_NAMES, because the front's own dispatcher runs the
    fan-out before run_tool is reached). It is left out of the door loop and
    named here rather than quietly passing: the schema still does not carry
    it, and the dispatcher carve-out is a separate question from this gate.
    """
    c = bare()
    have = names(c)
    for gone in sorted(ON_THE_FRONT):
        assert gone not in have, (
            f"{gone} is in FRONT_ADMIN and this context never said the turn "
            "may have it; a missing flag is not a grant")
        assert not tools.tool_offered(gone, c), (
            f"{gone} is offered on a context that never set the flag")
        if gone in tools.FRONT_DISPATCH_NAMES:
            continue
        assert not tools.front_call_allowed(gone, None, c), (
            f"the door let {gone} through on a context with no flag")


def test_the_door_refuses_with_no_context_at_all():
    """A call that arrives with no turn behind it is the least informed case
    there is: nothing in the admin block runs."""
    assert not tools.tool_offered("memory_file", None)
    assert not tools.front_call_allowed("memory_file", None, None)
    assert "admin tool" in tools._not_offered("memory_file", None)


def test_the_granting_config_still_gets_them():
    """The other direction, so the gate cannot be satisfied by refusing
    everything: use_toolsets admin opens the block on the same context."""
    c = bare(enabled_toolsets=set(tools.front_default_toolsets()) | {"admin"})
    have = names(c)
    for want in sorted(ON_THE_FRONT):
        assert want in have, f"admin was granted and {want} is still hidden"
        assert tools.tool_offered(want, c)


def test_the_flag_on_is_the_same_thing_as_the_default():
    """A closed turn and a context that never set the flag are one schema."""
    closed = bare(front_admin_gate=True)
    unset = bare()
    assert names(closed) == names(unset)
    assert len(json.dumps(tools.filter_tools(tools.FRONT_TOOLS, closed))) == \
        len(json.dumps(tools.filter_tools(tools.FRONT_TOOLS, unset)))


def test_a_worker_keeps_its_own_admin_tools():
    """The carve-out the closed default needs. device_status is a worker tool
    that happens to sit in FRONT_ADMIN for the front's byte budget; a worker's
    catalog must not lose it because its context never carried a front's
    flag."""
    c = bare(enabled_toolsets=None, is_worker=True)
    worker = {t["function"]["name"]
              for t in tools.filter_tools(tools.worker_catalog(c, []), c)}
    for keep in ("device_status",):
        assert keep in worker, (
            f"{keep} is a worker tool; the admin gate is the front's budget "
            "and must not reach a worker's catalog")
    # the front-only admin names never reach a worker's catalog, gate or no
    # gate: the catalog is what a worker's door reads
    assert "memory_file" not in worker and "commitment" not in worker


def test_the_refusal_names_the_way_forward():
    """A closed gate that refuses without saying how to open it is a dead end
    the model cannot recover from in the same turn."""
    line = tools._not_offered("memory_file", bare())
    assert "admin tool" in line and "use_toolsets" in line
