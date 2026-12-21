"""The command table: one entry per name, and only the intended prefixes.

This is names, not behaviour. A duplicate name is two handlers under one word,
where whichever dispatch runs first wins and the other sits dead - which is
exactly what happened on 12-17 when a second /memory was added beside the one
whose body was store.memory_dump(20): the new answer replaced the old one while
the old code stayed in the file looking alive.

The prefix pairs are the same idea one layer out: /memory-log and
/memory-restore are subcommands of /memory by name, so they are expected, and
anything else that reads as a subcommand of a different command is a decision
somebody should make on purpose.
"""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus.agent import Solus  # noqa: E402

#: the only name pairs where one command's name is another's prefix. Empty
#: since F of the no-commands plan (12-21) left one name; a pair appearing
#: here again means a command came back as a subcommand of another.
EXPECTED_PREFIX_PAIRS = set()


def _names():
    return [c[0] for c in Solus.COMMANDS]


def test_no_command_name_is_listed_twice():
    names = _names()
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert not dupes, (
        f"these command names are listed more than once: {dupes}. One entry "
        "per name: the first dispatch wins and the second handler is dead "
        "code that still looks alive.")


def test_only_the_intended_names_are_prefixes_of_another():
    names = _names()
    pairs = {(a, b) for a in names for b in names
             if a != b and b.startswith(a)}
    assert pairs == EXPECTED_PREFIX_PAIRS, (
        "the command prefix pairs changed: "
        f"added {sorted(pairs - EXPECTED_PREFIX_PAIRS)}, "
        f"gone {sorted(EXPECTED_PREFIX_PAIRS - pairs)}. A name that is a "
        "prefix of another reads as its subcommand; say which it is.")


def test_every_name_starts_with_a_slash_and_has_a_usage_line():
    for name, usage, desc, *_rest in Solus.COMMANDS:
        assert name.startswith("/"), name
        assert usage.startswith(name), (name, usage)
        assert desc.strip(), name
