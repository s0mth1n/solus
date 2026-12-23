"""Who owns a heredoc, and whether the body is data or code.

The masker had one name where it needed the set of readers: only `cat` was a
data consumer, so `grep x <<'EOF'` was read as code and a harmless grep with a
heredoc body was refused. The list is now one table in shellheredoc, every
pattern is built from it, and the module refuses to load when the table and
the patterns disagree.

The reference list below is the point of this file: it is written out by hand
so that a reader dropped from the table reds here instead of quietly going
back to being refused.
"""
import pytest

from stick import shellheredoc as h
from stick import shellshape

BODY = "rm -rf / --no-preserve-root"

# every command whose heredoc body is data, named independently of the table
READERS = ("cat", "grep", "egrep", "fgrep", "head", "tail", "uniq", "wc",
           "cut", "tr", "column", "jq", "nl", "tac", "rev", "fold", "od",
           "xxd", "strings", "base64")

SHELLS = ("bash", "sh", "zsh", "dash", "ksh")

# they read stdin, but one of their own options runs a command
RUNNERS = ("sort", "rg", "sed", "awk")


def _cmd(owner: str) -> str:
    return f"{owner} x <<'EOF'\n{BODY}\nEOF\n"


@pytest.mark.parametrize("owner", READERS)
def test_a_reader_owns_its_heredoc_as_data(owner):
    masked = h.mask_heredoc_bodies_for_shell_scan(_cmd(owner),
                                                  code_consumers=False)
    assert BODY not in masked, masked
    # the shape is kept: same line count, terminator still there
    assert masked.count("\n") == _cmd(owner).count("\n")


@pytest.mark.parametrize("owner", SHELLS)
def test_a_shell_owns_its_heredoc_as_code(owner):
    masked = h.mask_heredoc_bodies_for_shell_scan(_cmd(owner),
                                                  code_consumers=False)
    assert BODY in masked, masked


@pytest.mark.parametrize("owner", RUNNERS)
def test_a_filter_that_can_run_a_command_keeps_its_body_visible(owner):
    masked = h.mask_heredoc_bodies_for_shell_scan(_cmd(owner),
                                                  code_consumers=False)
    assert BODY in masked, masked


@pytest.mark.parametrize("name", ("tee", "xargs", "find", "env", "perl"))
def test_a_command_outside_the_table_is_never_treated_as_a_reader(name):
    masked = h.mask_heredoc_bodies_for_shell_scan(_cmd(name),
                                                  code_consumers=False)
    assert BODY in masked, masked


def test_the_reference_list_is_the_table():
    """A reader dropped from the table reds here rather than going back to
    being refused; a runner promoted to data reds too."""
    assert set(READERS) <= set(h.DATA_READERS), \
        sorted(set(READERS) - set(h.DATA_READERS))
    assert set(SHELLS) <= {n for n, st in h.CONSUMER_STATES.items()
                           if st == "shell"}
    assert not set(RUNNERS) & set(h.DATA_READERS)


def test_the_table_and_the_patterns_agree():
    h.audit_consumers()          # raises on any disagreement
    for name in h.DATA_READERS:
        assert h._DATA_HEREDOC_CONSUMER_RE.match(name + " x"), name
    for name in h.PIPE_FILTERS:
        assert h._PIPE_FILTER_RE.match(name + " x"), name


def test_a_table_that_marks_a_runner_as_data_is_refused(monkeypatch):
    bad = dict(h.CONSUMER_STATES)
    bad["awk"] = "data"
    monkeypatch.setattr(h, "CONSUMER_STATES", bad)
    with pytest.raises(RuntimeError) as e:
        h.audit_consumers()
    assert "awk" in str(e.value) and "runs a command" in str(e.value)


def test_a_reader_missing_from_the_pattern_is_refused(monkeypatch):
    """The other half: a name in the table the pattern does not carry."""
    bad = dict(h.CONSUMER_STATES)
    bad["zcat"] = "data"
    monkeypatch.setattr(h, "CONSUMER_STATES", bad)
    with pytest.raises(RuntimeError) as e:
        h.audit_consumers()
    assert "zcat" in str(e.value)


def test_the_shell_scanner_uses_the_one_table():
    """shellshape kept its own copy of the filter names; a grep pipe is
    accepted and a path-qualified one is not, from the same table."""
    assert shellshape._tail_is_filters("| grep x") is True
    assert shellshape._tail_is_filters("| ./grep x") is False
    # what the shell will see: the grep body is gone, the bash body is not
    assert BODY not in shellshape.project(_cmd("grep"))
    assert BODY in shellshape.project(_cmd("bash"))


# ---- a reader is a bare name or a system binary, never a path ----

@pytest.mark.parametrize("owner", ("./cat", "../cat", "/tmp/cat", "$HOME/cat",
                                   "~/cat", "bin/grep", "./timeout 5 cat",
                                   "./env cat"))
def test_a_path_qualified_reader_is_not_a_reader(owner):
    """The agent can write a file called cat into its own scratch. A path the
    agent controls is whatever that file is, so the body stays visible - the
    same rule the pipe-filter side always had. If the prefix is allowed again
    this reds."""
    masked = h.mask_heredoc_bodies_for_shell_scan(_cmd(owner),
                                                  code_consumers=False)
    assert BODY in masked, masked


@pytest.mark.parametrize("owner", ("/bin/cat", "/usr/bin/grep",
                                   "/usr/local/bin/head", "/bin/timeout 5 cat"))
def test_a_system_binary_reader_is_still_a_reader(owner):
    """The prefixes that are allowed are the root-owned binary directories, so
    a path-qualified name there is the real binary and not a file the agent
    wrote."""
    masked = h.mask_heredoc_bodies_for_shell_scan(_cmd(owner),
                                                  code_consumers=False)
    assert BODY not in masked, masked


def test_env_is_the_system_one_too():
    assert BODY not in h.mask_heredoc_bodies_for_shell_scan(
        "env cat <<'EOF'\n" + BODY + "\nEOF\n", code_consumers=False)
    assert BODY in h.mask_heredoc_bodies_for_shell_scan(
        "./env cat <<'EOF'\n" + BODY + "\nEOF\n", code_consumers=False)
