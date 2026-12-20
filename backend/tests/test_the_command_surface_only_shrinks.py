"""The command surface may shrink; it may not grow.

VISION.md says "Solus has no commands", and the tree disagrees: 48 of them are
registered with Telegram on boot (`setMyCommands`, `telegram.py`), which is what
epic #39 exists to remove. A gate that asserted the rule would be red on arrival
and would be deleted within a day, so this is a ratchet instead: the list below
is what exists today, and adding a command reds it. Removing one is the point -
when that happens, shrink the list in the same commit so the ratchet stays
honest about what is left.

THE FALSE EDIT THIS IS BUILT TO CATCH: someone adds a command while the rule
still says there are none. Before this test, inverting the rule's sentence in
VISION.md broke nothing at all.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus.agent import Solus

FROZEN = ['/ack', '/approve', '/archives', '/audit', '/backups', '/board', '/brief', '/compress', '/context', '/ctx', '/deliveries', '/deny', '/docs', '/goal', '/help', '/history', '/incidents', '/memory', '/memory-log', '/memory-restore', '/model', '/new', '/pair', '/pause', '/project', '/prune-report', '/ps', '/restore', '/resume', '/retry', '/rules', '/runs', '/schedules', '/score', '/setup', '/skills', '/status', '/stop', '/style', '/tasks', '/todo', '/unschedule', '/update', '/usage', '/voice', '/watches', '/why', '/wyd']


def test_no_command_was_added():
    names = {c[0] for c in Solus.COMMANDS}
    added = sorted(names - set(FROZEN))
    assert not added, (
        "a command was added: %s. VISION.md says Solus has no commands and "
        "epic #39 is removing the ones that are left, so a new one is a "
        "regression rather than a feature." % added)


def test_a_removed_command_tightens_the_ratchet():
    names = {c[0] for c in Solus.COMMANDS}
    gone = sorted(set(FROZEN) - names)
    assert not gone, (
        "these commands are gone (%s): shrink FROZEN in this file so the "
        "ratchet records what is actually left." % gone)
