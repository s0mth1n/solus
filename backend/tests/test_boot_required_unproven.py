"""A required sandbox that could not be proven must not stop the bot.

His box went into a restart loop twice. The first time the probe called its
own preconditions a leak; the second time, with the classification fixed, the
boot still raised SystemExit because the sandbox was required and not proven,
so systemd retried and the install stopped at step 9 (main 12-16).

Required-and-unproven means: start, refuse every shell command, and say why.
Never "do not start".
"""

from solus import __main__ as entry


def test_required_and_unproven_starts_with_a_note():
    note = entry._sandbox_boot_note(True, False, "the probe could not run")
    assert "starting anyway" in note
    assert "refused" in note
    assert "the probe could not run" in note


def test_nothing_is_said_when_it_is_not_required():
    assert entry._sandbox_boot_note(False, False, "x") == ""


def test_nothing_is_said_when_it_is_proven():
    assert entry._sandbox_boot_note(True, True, "") == ""


def test_the_boot_path_has_no_exit_on_an_unproven_sandbox():
    """The old path raised SystemExit; a source check is enough to keep a
    refusal from creeping back in beside the note."""
    import inspect
    src = inspect.getsource(entry.amain)
    assert "Refusing to start with an unusable shell" not in src
