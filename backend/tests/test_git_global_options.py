"""git's global options, against git itself.

THE LIST IS THE PROBLEM, NOT THE PARSER (12-17). `_git_subcommand` walks past
the options that sit between the verb and the subcommand, and it can only do
that if it knows which options eat the next word. That knowledge is a
hand-written list of another program's flags, so it is a list of the flags
that existed when it was written - the first version was missing
--shallow-file, which git 2.34 does take with a space, and
`git --shallow-file /tmp/x push` read as a local command.

So this file tests the list three ways:
  - the shapes that were found by hand, pinned so they stay fixed;
  - each entry, against the binary, asking whether git really eats the next
    word after it;
  - git's own usage line, so an option a later git adds fails here instead of
    quietly letting a subcommand hide behind it.

The dotted/undotted pair at the top is the one that matters most: the first
fix for the env filter dropped every NAME=value token wherever it sat, which
ate the argument of `git -c a=b push`. The dotted form survived only because
a dot makes it not look like an assignment, which is exactly why the hole was
invisible in the case that was tested.
"""
import os
import re
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stick import shellrun  # noqa: E402


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, timeout=30)


# --------------------------------------------------------------- the shapes
#
# Every line here was driven by hand on main and on the branch that changed
# the rule. The first four are the ones that were WRONG on one of the two.
@pytest.mark.parametrize("cmd,expect", [
    # the leading assignment is dropped, and what follows it still decides
    ("FOO=1 git -C /repo push", True),
    ("FOO=1 BAR=2 git push", True),
    # the argument of -c must NOT be dropped: `a=b` looks like an assignment
    # and is not one, and eating it leaves -c to swallow the subcommand
    ("git -c a=b push", True),
    ("git -c x=1 push", True),
    ("git -c a=b fetch", True),
    ("git -c a=b -c c=d fetch", True),
    ("FOO=1 git -c a=b push", True),
    # the dotted form is the one that hid the bug: it never matched the
    # assignment pattern, so it kept working while the undotted form broke
    ("git -c user.name=x push", True),
    # and a config argument with no subcommand is still local
    ("git -c a=b status", False),
    ("git -c a=b", False),
    # options that eat their argument, with the subcommand after them
    ("git -C /repo push", True),
    ("git -C /repo pull", True),
    ("git --git-dir /x/.git push", True),
    ("git --git-dir=/x/.git push", True),
    ("git --work-tree /x push", True),
    ("git --namespace /x push", True),
    ("git --config-env a=b push", True),
    # the one the first version of the list was missing
    ("git --shallow-file /tmp/x push", True),
    ("git --shallow-file /tmp/x status", False),
    # --exec-path prints and exits, so it takes no argument and the word
    # after it is the subcommand
    ("git --exec-path push", True),
    # the print-only gate, unchanged by this file but next to it in the rule
    ("pip --version", False),
    ("pip", False),
    ("pip install requests", True),
    ("curl -h", False),
    ("curl https://x/y", True),
    ("pip --version && pip install x", True),
    ("pip --version; wget https://x/y", True),
])
def test_what_a_command_does_decides(cmd, expect):
    assert shellrun.wants_network(cmd) is expect, cmd


# ------------------------------------------------------- the two lists, apart
def test_no_option_is_in_both_lists():
    both = shellrun._GIT_ARG_OPTS & shellrun._GIT_FLAGS
    assert not both, f"an option cannot both eat the next word and not: {both}"


# ------------------------------------------------------ each entry, the binary
def _eats_the_next_word(opt, tmp_path):
    """Ask git itself: does `git <opt> SENTINEL rev-parse --git-dir` consume
    SENTINEL, or is SENTINEL read as the subcommand?

    A consumed word shows up as that option's own complaint (git -c: "key does
    not contain a section", --git-dir: "not a git repository") or as the
    subcommand running. An unconsumed one is always the same sentence: git:
    '<SENTINEL>' is not a git command."""
    r = _git(opt, "SENTINEL", "rev-parse", "--git-dir", cwd=tmp_path)
    out = (r.stdout or "") + (r.stderr or "")
    return "is not a git command" not in out, out


@pytest.mark.parametrize("opt", sorted(shellrun._GIT_ARG_OPTS))
def test_every_argument_option_really_eats_the_next_word(opt, tmp_path):
    eaten, out = _eats_the_next_word(opt, tmp_path)
    assert eaten, (
        f"{opt} is listed as taking an argument, but git read the next word "
        f"as the subcommand: {out[:200]}")


# the flags that print something and exit: they never reach a subcommand, so
# the sentence above cannot appear either. Named rather than skipped quietly.
_PRINT_AND_EXIT = {"--version", "-v", "--help", "-h", "--html-path",
                   "--man-path", "--info-path", "--exec-path"}


def _this_git_knows(opt, tmp_path):
    """Whether the installed git recognises this option at all.

    THE LIST IS NEWER THAN THE BOX SOMETIMES (12-19). `_GIT_FLAGS` is fed by
    git's own usage line, so it carries options that arrived after whatever git
    a machine has: the CI runner's 2.56 names --no-advice and --no-lazy-fetch
    and the 2.34 here does not. Asking this git whether it takes the word is
    only a question it can answer about an option it has."""
    r = _git(opt, "--version", cwd=tmp_path)
    out = ((r.stdout or "") + (r.stderr or "")).lower()
    return r.returncode == 0 and "unknown option" not in out


@pytest.mark.parametrize("opt", sorted(shellrun._GIT_FLAGS - _PRINT_AND_EXIT))
def test_every_flag_option_leaves_the_next_word_as_the_subcommand(
        opt, tmp_path):
    if not _this_git_knows(opt, tmp_path):
        pytest.skip(f"this git does not know {opt}; a newer git covers it")
    eaten, out = _eats_the_next_word(opt, tmp_path)
    assert not eaten, (
        f"{opt} is listed as taking no argument, but git ate the next word: "
        f"{out[:200]}")


@pytest.mark.parametrize("opt", sorted(_PRINT_AND_EXIT))
def test_the_print_and_exit_flags_do_reach_a_subcommand_never(opt, tmp_path):
    r = _git(opt, "SENTINEL", "rev-parse", "--git-dir", cwd=tmp_path)
    out = (r.stdout or "") + (r.stderr or "")
    assert out.strip(), f"git {opt} printed nothing at all"
    assert ".git" != out.strip(), (
        f"git {opt} ran the subcommand: it takes an argument after all")


# ------------------------------------------------ git's own list, so it drifts
def test_every_space_argument_option_in_gits_usage_is_in_our_list(tmp_path):
    """THE DRIFT CATCHER (12-17). A later git adds an option that eats the
    next word, and this list is the last place anyone looks. git's usage line
    spells an option that takes a following word as `[-X <path>]`, so that
    shape is what is compared - not the `=<path>` ones, which git also accepts
    with a space for some options and which are already covered above."""
    r = _git(cwd=tmp_path)          # no arguments: the usage line
    usage = (r.stdout or "") + (r.stderr or "")
    found = set()
    for m in re.finditer(r"\[(-[A-Za-z][\w-]*)\s+<", usage):
        found.add(m.group(1))
    assert found, "git printed no usage line to compare against: " + usage[:200]
    missing = found - shellrun._GIT_ARG_OPTS
    assert not missing, (
        "GIT TAKES AN ARGUMENT HERE AND THE RULE DOES NOT KNOW IT.\n"
        f"  missing from stick/shellrun.py _GIT_ARG_OPTS: "
        f"{', '.join(sorted(missing))}\n"
        f"  git's usage shows them as [-X <arg>]: {', '.join(sorted(found))}\n"
        "  what it costs: the option eats the next word, so the word after it "
        "is read as the subcommand and a `git --opt <path> push` is classified "
        "as a local command.\n"
        "  fix: add each one to _GIT_ARG_OPTS in stick/shellrun.py, then add "
        "the shape to test_what_a_command_does_decides so it stays pinned.")


def test_no_known_option_is_left_out_of_both_lists(tmp_path):
    """Every option git's usage mentions has to be on one side or the other,
    so an option cannot be added to git and silently land in neither."""
    r = _git(cwd=tmp_path)
    usage = (r.stdout or "") + (r.stderr or "")
    named = set(re.findall(r"\[(-{1,2}[A-Za-z][\w-]*)", usage))
    named |= set(re.findall(r"\|\s*(-{1,2}[A-Za-z][\w-]*)", usage))
    unknown = {o for o in named
               if o not in shellrun._GIT_ARG_OPTS
               and o not in shellrun._GIT_FLAGS
               and o not in ("-h",)}
    assert not unknown, (
        "GIT NAMES AN OPTION THIS RULE HAS NEVER HEARD OF.\n"
        f"  not in _GIT_ARG_OPTS and not in _GIT_FLAGS: "
        f"{', '.join(sorted(unknown))}\n"
        "  fix: put each one on the side git puts it on - an option that takes "
        "a following word goes in _GIT_ARG_OPTS, one that does not goes in "
        "_GIT_FLAGS - and say in the commit which of the two the binary showed.")
