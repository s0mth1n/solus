"""An entry one test leaves in a module-level registry is gone before the
next one runs.

The env fixture covers os.environ; this covers the registries the app keeps
in its own modules. A registered secret is the sharpest case: it is redacted
from every later test's text, so a test that registers one and walks away
changes what the next file sees - the same false red as the loop policy, one
layer up.
"""
from conftest import restore_shared, snapshot_shared

from solus import reacts, redact

_CANARY = "sk-live-registry-isolation-probe-9f2c"


def test_the_snapshot_restores_a_registry_in_place():
    before = snapshot_shared()
    held = redact._LITERALS
    redact.register_secret(_CANARY)
    reacts.DECISIONS["probe"] = "decided"
    assert _CANARY in redact._LITERALS
    restore_shared(before)
    assert _CANARY not in redact._LITERALS
    assert "probe" not in reacts.DECISIONS
    # restored in place: code that already holds the container sees the old
    # contents rather than a new object it never knew about
    assert redact._LITERALS is held


def test_a_registered_secret_survives_this_test_only():
    redact.register_secret(_CANARY)
    assert _CANARY in redact._LITERALS


def test_the_next_test_does_not_see_it():
    # runs after the test above in file order: the fixture is what makes
    # this true, and this is the test that says so if it ever stops
    assert _CANARY not in redact._LITERALS, sorted(redact._LITERALS)[:5]
