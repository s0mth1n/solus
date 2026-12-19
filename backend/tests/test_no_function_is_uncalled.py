"""The gate for a function nobody calls, and the test that keeps it honest.

Three bugs in a row were one shape: `hooks.start`, `_heartbeat_once` and
`_take_settled_obligation` were written, reviewed, and called by nobody, so
the feature did not exist while the code said it did. The scan is
scripts/no_caller.py; this is the test that runs it over the real tree and the
one that plants an uncalled function to prove the scan can still see one.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import no_caller  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
SOLUS = os.path.join(BACKEND, "solus")


def _tree(tmp_path, files):
    root = tmp_path / "pkg"
    root.mkdir()
    for name, body in files.items():
        (root / name).write_text(body)
    return str(root)


def test_no_function_in_solus_is_uncalled():
    """The real tree. Every name the scan finds must already be defended in
    the allowlist - so a function added and wired to nothing breaks the
    build, which is the whole point of the scan."""
    allow = no_caller.load_allowlist()
    finds = no_caller.scan(SOLUS, allow=allow)
    assert finds == [], "\n".join(
        f"{f['file'].replace(BACKEND + os.sep, '')}:{f['line']}: {f['name']}"
        for f in finds)


def test_the_allowlist_lines_all_carry_a_reason():
    """A line without a reason is a name nobody defended."""
    allow = no_caller.load_allowlist()
    assert allow
    assert all(reason.strip() for reason in allow.values())


def test_an_allowlist_line_with_no_reason_is_an_error(tmp_path):
    path = tmp_path / "allow.txt"
    path.write_text("_dead_one\n")
    with pytest.raises(ValueError) as exc:
        no_caller.load_allowlist(str(path))
    assert "_dead_one" in str(exc.value)


def test_an_uncalled_function_is_found(tmp_path):
    """The shape of the bug: defined once, referenced nowhere. `run` is the
    control - it is called at module level, so only the one find is real."""
    root = _tree(tmp_path, {"agent.py": (
        "def _heartbeat_once(cfg):\n"
        "    return cfg\n"
        "\n"
        "def run():\n"
        "    return 1\n"
        "\n"
        "run()\n")})
    finds = no_caller.scan(root)
    assert [f["name"] for f in finds] == ["_heartbeat_once"]
    assert no_caller.main([root]) == 1


def test_a_function_that_is_called_is_not_found(tmp_path):
    """The other direction: a check that flagged every function would be
    satisfied by failing the whole tree."""
    root = _tree(tmp_path, {"agent.py": (
        "def _heartbeat_once(cfg):\n"
        "    return cfg\n"
        "\n"
        "def run():\n"
        "    return _heartbeat_once(3)\n"
        "\n"
        "run()\n")})
    assert no_caller.scan(root) == []
    assert no_caller.main([root]) == 0


def test_a_method_called_through_self_is_not_found(tmp_path):
    root = _tree(tmp_path, {"agent.py": (
        "class Agent:\n"
        "    def _owner_hm(self, ts):\n"
        "        return ts\n"
        "\n"
        "    def say(self):\n"
        "        return self._owner_hm(1)\n"
        "\n"
        "Agent().say()\n")})
    assert no_caller.scan(root) == []


def test_a_name_called_only_by_a_test_is_not_found(tmp_path):
    """A helper the tests drive has a caller. Deleting it would red them, so
    it is not this check's find."""
    root = _tree(tmp_path, {
        "agent.py": ("def set_client_factory(factory):\n"
                     "    return factory\n"),
    })
    # the caller lives outside the scanned root, as the real tests do
    (tmp_path / "test_pkg.py").write_text(
        "from pkg import agent\n"
        "def test_it():\n"
        "    assert agent.set_client_factory(None) is None\n")
    assert no_caller.scan(root) == []


def test_a_name_called_only_through_a_string_is_not_found(tmp_path):
    """A tool registered by name, a route table entry and a getattr dispatch
    all call a function without naming it as a call."""
    root = _tree(tmp_path, {
        "agent.py": ("def _retitle(task, note):\n"
                     "    return task\n"
                     "\n"
                     "TOOLS = {'retitle': '_retitle'}\n"),
    })
    assert no_caller.scan(root) == []


def test_a_recursive_function_with_no_caller_is_still_found(tmp_path):
    """A call inside the definition is not a caller, or the one function
    that can call itself would hide from the scan for ever."""
    root = _tree(tmp_path, {"agent.py": (
        "def _walk(node):\n"
        "    return _walk(node) if node else None\n")})
    assert [f["name"] for f in no_caller.scan(root)] == ["_walk"]
