"""The count script has to measure handlers, not spellings.

The first version treated any name starting with phone_ as handled, so a
phone_bogus_tool with nothing behind it read as unhandled: 0 and the phone
count simply went up. The gate found it: the number a row cites must not be
reachable by a tool that only looks like one.

What is pinned here: a name the phone module declares but its _dispatch does
not answer is unhandled, a name it does answer is handled, and the real tree
comes back clean.
"""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "count_tools.py"


def _load():
    spec = importlib.util.spec_from_file_location("count_tools", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_declared_phone_name_with_no_dispatch_branch_is_unhandled():
    ct = _load()
    # declared in phone.tools(), answered by nothing
    assert ct.unhandled_names(["phone_bogus_tool"], set(),
                              {"phone_bogus_tool"}) == ["phone_bogus_tool"]


def test_a_phone_name_the_dispatch_answers_is_handled():
    ct = _load()
    assert "phone_ping" in ct._phone_dispatch_names()
    assert ct.unhandled_names(["phone_ping"], set(), {"phone_ping"}) == []


def test_a_name_in_neither_table_is_unhandled():
    ct = _load()
    assert ct.unhandled_names(["bogus_plain_tool"], set(), set()) == [
        "bogus_plain_tool"]


def test_the_turn_loop_names_are_handled_without_an_impl():
    ct = _load()
    assert ct.unhandled_names(["delegate_task"], set(), set()) == []


def test_the_real_tree_has_nothing_unhandled():
    ct = _load()
    from solus import phone, tools
    front = ct._names(tools.FRONT_TOOLS) + ct._names(phone.tools())
    worker = ct._names(tools.WORKER_TOOLS) + ct._names(tools.GOOGLE_TOOLS)
    distinct = sorted(set(front) | set(worker))
    phone_names = set(ct._names(phone.tools()))
    assert ct.unhandled_names(distinct, set(tools._IMPLS), phone_names) == []
    # and the three world tools are among them
    assert {"weather", "convert", "date_math"} <= set(distinct)


def test_a_front_tool_exempted_as_turn_loop_still_needs_an_impl():
    """THE HOLE THIS ROW FOUND (12-17). need_access was offered in
    FRONT_TOOLS, exempted from the unhandled check as a _TURN_LOOP name, and
    had no impl in _IMPLS - so a worker's call was handed back to the front
    and the front ran "unknown tool need_access": a blocked worker could not
    say what it needed, and the count script said the tree was clean.

    The exemption is about the worker's dispatch. A name the FRONT is also
    offered has to be runnable from the front's path, and that path is
    run_tool."""
    from solus import tools
    # the precise shape: WORKER_ONLY says the tool is the worker's, and being
    # in FRONT_TOOLS as well means the front can be handed it. The front's
    # path is run_tool, so it needs an impl; the turn-loop exemption is about
    # the worker's dispatch and says nothing about this one.
    front = {t["function"]["name"] for t in tools.FRONT_TOOLS}
    missing = sorted(n for n in front & set(tools.WORKER_ONLY)
                     if n not in tools._IMPLS)
    assert not missing, (
        "worker-only, offered to the front, and nothing for run_tool to "
        "call: " + ", ".join(missing))
