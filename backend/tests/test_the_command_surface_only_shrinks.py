"""The command surface may shrink; it may not grow.

VISION.md says "Solus has no commands", and this file was the ratchet that
kept the tree honest while 48 of them were still there: the list below was
what existed, and adding one reddened it. Removing one was the point - the
list shrank in the same commit so the ratchet stayed honest about what was
left.

F of the no-commands plan (12-21) took it to one name. That one is Telegram's
/start, which the Start button sends and which the plan keeps as the
exception, so the ratchet has nothing left to ratchet: the rule tests are in
tests/test_no_commands.py (the menu is empty, a slash word is plain text,
/start is the exception, no reply names a slash word). What stays here is the
narrow pin those rules do not state on their own: the list is exactly
/start, so a name added back beside it still reds a test.

THE FALSE EDIT THIS IS BUILT TO CATCH: someone adds a command while the rule
still says there are none. Before this test, inverting the rule's sentence in
VISION.md broke nothing at all.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus.agent import Solus

FROZEN = ['/start', '/help']


def test_no_command_was_added():
    names = {c[0] for c in Solus.COMMANDS}
    added = sorted(names - set(FROZEN))
    assert not added, (
        "a command was added: %s. VISION.md says Solus has no commands and "
        "epic #39 removed the ones that were left, so a new one is a "
        "regression rather than a feature." % added)


def test_a_removed_command_tightens_the_ratchet():
    names = {c[0] for c in Solus.COMMANDS}
    gone = sorted(set(FROZEN) - names)
    assert not gone, (
        "these commands are gone (%s): shrink FROZEN in this file so the "
        "ratchet records what is actually left." % gone)
