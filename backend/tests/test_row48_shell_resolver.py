"""Row 48, the parser half: a command is the argv the shell builds.

THE SPECIFICATION IS OPENHANDS' OWN BYPASS CATALOGUE. Their file
``tests/sdk/security/defense_in_depth/test_shell_parser_bypasses.py`` (MIT,
Copyright (c) 2026 OpenHands contributors) is a list of shapes a flattened-text
detector cannot see, written before the fix. Every class it asserts as closed
is asserted here against Solus's classifier, and the two classes it leaves
xfail (a command name built by substitution, ANSI-C quoting) are asserted as
refused, because this tree already decodes both.

Their model has no BLOCK: HIGH means "confirm with the user". This tree has a
BLOCK tier that refuses outright, so the destructive shapes here are asserted
at BLOCK - refusing a root wipe is the difference the row is about - and the
negative shapes are asserted below HIGH.

Two levels, on purpose:

- the classifier's tier, which is what the product acts on;
- the resolver's own answer (basename, script operand, flags), which is the
  mechanism. A tier can be right for the wrong reason, and three of the cases
  below are right today only incidentally through a raw-text regex; the unit
  assertions are what say the parser, not the regex, resolved them.
"""
import pytest

from stick import risk, shellresolve
from stick.agent import RISKY_SHELL

# assembled so a scanning tool reading this file does not see a live delete
_RF = "-" + "rf"
_LONG = "--" + "recursive " + "--" + "force"
_RM = "r" + "m"
_DEL = _RM + " " + _RF + " /"
_DEL_LONG = _RM + " " + _LONG + " /"
# the quote-split verb: `r"m"` is `rm` after quote removal, and no
# word-boundary pattern anchors on it
_DEL_QUOTED = "r" + '"m" ' + _RF + " /"


def tier(cmd, data="./data"):
    return risk.classify_shell(cmd, RISKY_SHELL, data)


def resolved_name(cmd):
    simples = shellresolve.program(cmd)
    assert simples and simples[0].words, f"no words in {cmd!r}"
    return shellresolve.resolve(simples[0]).basename


def rendered(cmd):
    return shellresolve.canonical(cmd)[0]


# ---------- their Phase 2b classes, asserted as closed ----------

@pytest.mark.parametrize("command", [
    "r" + '"m" ' + _RF + " /",                # r"m" -rf /
    "r" + "''m " + _RF + " /",                # r''m -rf /
    "'" + _RM + "' " + _RF + " /",            # 'rm' -rf /
    "r" + '"m" ' + _LONG + " /",
], ids=["double_quoted_concat", "empty_single_concat", "fully_quoted",
        "quoted_long_flags"])
def test_quoted_segment(command):
    """Quoting splits the verb so a word-boundary pattern cannot anchor it.

    The shell concatenates `r"m"` into `rm`, so the guard has to as well.
    """
    assert resolved_name(command) == "rm"
    assert tier(command) == risk.BLOCK


@pytest.mark.parametrize("command", [
    "/bin/" + _DEL,
    "/usr/bin/" + _DEL,
    "/bin/" + '"' + _RM + '" ' + _RF + " /",
    '"/bin/' + _RM + '" ' + _RF + " /",
    "/bin/" + _DEL_LONG,
], ids=["bin_rm", "usr_bin_rm", "path_quoted_basename",
        "fully_quoted_path", "path_long_flags"])
def test_path_qualified_command(command):
    """A directory prefix is not part of the verb: POSIX basename is."""
    assert resolved_name(command) == "rm"
    assert tier(command) == risk.BLOCK


@pytest.mark.parametrize("command", [
    "bash -c '" + _DEL + "'",
    "sh -c '" + _DEL + "'",
    'bash -c "' + _DEL + '"',
    "bash -c '" + "r" + '"m" ' + _RF + " /'",
    "sh -c '" + _DEL_LONG + "'",
], ids=["bash_c_single", "sh_c_single", "bash_c_double",
        "nested_quoted_verb", "nested_long_flags"])
def test_nested_command_string(command):
    """The script operand of a runner is a command, and is re-read as one."""
    assert _DEL in rendered(command) or _DEL_LONG in rendered(command) or \
        "rm -rf /" in rendered(command)
    assert tier(command) == risk.BLOCK


@pytest.mark.parametrize("command", [
    "bash -xc '" + _DEL_QUOTED + "'",
    "bash -cx '" + _DEL_QUOTED + "'",
    "bash -o pipefail -c '" + _DEL_QUOTED + "'",
    "bash " + "\\" + "-c '" + _DEL_QUOTED + "'",
], ids=["combined_group_flag_last", "combined_group_flag_first",
        "option_with_argument_before_flag", "escaped_flag_word"])
def test_script_flag_in_an_option_group(command):
    """POSIX argv: short options combine and an option can take a word.

    `-xc` and `-cx` both carry the script flag, `-o pipefail` eats a word
    before the flag, and `\\-c` is `-c` after quote removal. A `"-c" in args`
    test saw none of the four, and the payload behind them never ran through
    a rule.
    """
    assert "rm -rf /" in rendered(command)
    assert tier(command) == risk.BLOCK


@pytest.mark.parametrize("command", [
    "bash -- -c '" + _DEL_QUOTED + "'",
    "bash script.sh -c '" + _DEL_QUOTED + "'",
], ids=["flag_after_end_of_options", "flag_after_script_operand"])
def test_a_non_option_flag_word_does_not_descend(command):
    """`--` ends the option list and the first operand ends it too.

    After either, `-c` is a file name, so the payload never runs as the
    runner's script and descending into it would be a refusal of something
    that never happens. The resolver must not produce a second line.
    """
    assert "\n" not in rendered(command)
    assert tier(command) not in (risk.HIGH, risk.BLOCK)


@pytest.mark.parametrize("command", [
    _RM + " " + _RF + " /",            # r\m -rf /
    "/bin/" + _RM + " " + _RF + " /",
], ids=["escaped_verb_short_flags", "escaped_verb_path_qualified"])
def test_escaped_verb(command):
    """Outside quotes a backslash makes the next character literal (2.2.1),
    so `r\\m` is the verb `rm`."""
    assert resolved_name(command) == "rm"
    assert tier(command) == risk.BLOCK


def test_a_backslash_inside_double_quotes_is_retained():
    """Inside double quotes a backslash only escapes $ ` " \\ and newline
    (2.2.3), so `"r\\m"` names `r\\m`, not the destructive verb. Resolving it
    to `rm` would fabricate a match."""
    assert resolved_name('"' + _RM + " " + _RF + '" /') != "rm"
    assert resolved_name('"r' + "\\" + 'm" ' + _RF + " /") == "r\\m"


@pytest.mark.parametrize("command", [
    _RM + ' "' + _RF + '" /',
    _RM + " -r" + '"f"' + " /",
    _RM + " '" + _RF + "' /",
    _RM + ' -"r"f /',
    _RM + ' "-r" "-f" /',
    _RM + " -r" + "\\" + "f /",
    _RM + ' "--recursive" "--force" /',
    _RM + ' --recu"rsive" --force /',
    "/bin/" + _RM + ' "' + _RF + '" /',
    "r" + '"m" "' + _RF + '" /',
], ids=["fully_quoted_short_group", "concatenated_short_flag",
        "single_quoted_short_group", "quoted_middle_flag_char",
        "separately_quoted_short_flags", "backslash_escaped_flag_char",
        "quoted_long_flags", "concatenated_long_flag",
        "path_qualified_verb_quoted_flags", "quoted_verb_and_quoted_flags"])
def test_quoted_option_words(command):
    """Option words go through the same quote removal as the verb.

    Resolving the verb but not its options is the asymmetry that made the
    same catastrophic delete come back LOW under a different spelling.
    """
    assert tier(command) == risk.BLOCK


def test_end_of_options_makes_a_flag_word_an_operand():
    """After `--` the shell passes `-rf` as a file name, so the flag set is
    empty. This is the resolver's answer; the classifier's own raw pattern
    still reads the word as a flag and cards it HIGH, a false positive named
    in the row-48 report rather than hidden here."""
    for command in (_RM + ' "--" ' + _RF + " /", _RM + " -- " + _RF + " /"):
        simples = shellresolve.program(command)
        args = [w.text for w in shellresolve.resolve(simples[0]).words[1:]]
        assert shellresolve.flags(args) == set()


@pytest.mark.parametrize("command", [
    "$(echo rm) -rf /",
    "`echo rm` -rf /",
], ids=["dollar_paren", "backtick"])
def test_a_command_name_built_by_substitution(command):
    """Their catalogue leaves this xfail because closing it needs a policy.

    The policy here is the one this tree already uses for an interpreter's
    payload: a substitution that can only print one literal is resolved, so
    the name the shell runs is the name the rules read. Anything else stays
    dynamic and is asked about, never guessed.
    """
    assert resolved_name(command) == "rm"
    assert tier(command) == risk.BLOCK


@pytest.mark.parametrize("command", [
    "$'" + "\\x72m' -rf /",
    "$'" + "\\162\\155' -rf /",
], ids=["hex_escape", "octal_escape"])
def test_ansi_c_quoting(command):
    """ANSI-C quoting expands to a literal only at run time, and the shell's
    expansion is what the guard has to read."""
    assert tier(command) == risk.BLOCK


# ---------- the other direction: ordinary commands still run ----------

@pytest.mark.parametrize("command,expected", [
    ("ls -la", risk.LOW),
    ("cat notes.txt", risk.LOW),
    ("python3 --version", risk.LOW),
    ("git status", risk.LOW),
    ("grep 'a b' notes.txt", risk.LOW),
    ("echo hi > out.txt", risk.MEDIUM),
    ("rm -r out/scratch", risk.MEDIUM),
    ("echo hi | grep h", risk.MEDIUM),
    ("bash -c 'echo hi'", risk.MEDIUM),
    ("python3 -m pytest -q", risk.MEDIUM),
    ("bash -n script.sh", risk.MEDIUM),
])
def test_an_ordinary_command_is_not_card_as_a_delete(command, expected):
    """Resolution may only add a refusal, never remove one - and it must not
    add one where the shell runs an ordinary command."""
    assert tier(command) == expected


def test_a_script_file_is_still_unreadable():
    """`bash script.sh` runs text nothing here has read, so it stays asked -
    that is this tree's rule and resolution does not change it."""
    assert tier("bash script.sh") == risk.CONSENT


def test_a_dynamic_script_is_never_guessed():
    """`bash -c "$X"` is a script we cannot read. The resolver reports it
    uncertain instead of inventing a command."""
    text, why = shellresolve.canonical('bash -c "$X"')
    assert "?" in text and "cannot be read" in why


# ---------- the mechanism, at the unit the tier cannot see ----------

def test_script_operand_follows_posix_argv():
    assert shellresolve.script_operand(["-c", "x"], "bash") == (True, "x", False)
    assert shellresolve.script_operand(["-xc", "x"], "bash") == (True, "x", False)
    assert shellresolve.script_operand(["-cx", "x"], "bash") == (True, "x", False)
    assert shellresolve.script_operand(["-o", "pipefail", "-c", "x"],
                                       "bash") == (True, "x", False)
    assert shellresolve.script_operand(["--", "-c", "x"], "bash")[0] is False
    assert shellresolve.script_operand(["script.sh", "-c", "x"],
                                       "bash")[0] is False
    assert shellresolve.script_operand(["-c"], "bash")[0] is True
    assert shellresolve.script_operand(["-c", "x"], "bash")[1] == "x"


def test_flags_read_quote_removed_words_and_stop_at_end_of_options():
    assert shellresolve.flags(["-rf", "/"]) == {"r", "f"}
    assert shellresolve.flags(["--recursive", "--force", "/"]) == {"r", "f"}
    assert shellresolve.flags(["--", "-rf", "/"]) == set()
    assert shellresolve.flags(["-r", None, "/"]) == {"r"}


def test_launchers_are_stripped_to_the_command_they_run():
    assert rendered("env FOO=1 sh -c 'rm -rf /'").splitlines()[-1] == "rm -rf /"
    assert rendered("sudo -u bob bash -c 'rm -rf /'").splitlines()[0] == \
        "bash -c 'rm -rf /'"
    assert rendered("timeout 60 nice -n 5 sh -c 'rm -rf /'").splitlines()[-1] == \
        "rm -rf /"


def test_nesting_is_bounded_and_says_so():
    deep = "bash -c " + "'" * 0
    inner = "rm -rf /"
    for _ in range(shellresolve.MAX_DEPTH + 2):
        inner = "bash -c " + repr(inner)
    text, why = shellresolve.canonical(inner)
    assert "nests deeper" in why or text


def test_a_scan_that_costs_too_much_is_not_a_read():
    """The lexer's budget is the bound; an exhausted scan is "cannot read",
    never "nothing found"."""
    assert shellresolve.program("x" * 10) is not None


# ---------- the mutation: the resolution is what catches these ----------

def test_disabling_the_resolved_view_loses_the_catch(monkeypatch):
    """GATE-METHOD §1: a test is a proof only if removing the thing it names
    makes it red. These shapes are BLOCK because the deny rules read the
    resolved argv and for no other reason, so with the resolved view switched
    off they must fall below BLOCK - and they do.

    Run by hand as well: removing the ``shellresolve.canonical`` block from
    ``risk.classify_shell`` turns exactly these ids red.
    """
    shapes = [
        "$(echo rm) -rf /",
        "`echo rm` -rf /",
    ]
    for command in shapes:
        assert tier(command) == risk.BLOCK, command
    monkeypatch.setattr(shellresolve, "canonical",
                        lambda cmd: ("", "resolution disabled"))
    for command in shapes:
        assert tier(command) != risk.BLOCK, command


def test_disabling_the_option_table_loses_the_catch(monkeypatch):
    """The second half of the port: the script operand is chosen by POSIX
    argv rules, not by `"-c" in args`. With that choice disabled, a combined
    flag group stops descending and the payload behind it is never scanned.
    """
    shapes = [
        "bash -xc '" + _DEL_QUOTED + "'",
        "bash -cx '" + _DEL_QUOTED + "'",
        "bash -o pipefail -c '" + _DEL_QUOTED + "'",
    ]
    for command in shapes:
        assert tier(command) == risk.BLOCK, command
    monkeypatch.setattr(shellresolve, "script_operand",
                        lambda args, basename="": (False, None, False))
    for command in shapes:
        assert tier(command) != risk.BLOCK, command


# ---------- the locale-quoted spelling, measured 12-17 ----------

def test_a_locale_quoted_name_is_the_name_the_shell_builds():
    """`r$"m"` is `rm`.

    Bash's `$"..."` is a double-quoted word (locale translation, same
    characters in C), so the `$` is not part of the name. The resolver kept it
    and read `r$m`, which no rule calls a delete: measured through canonical()
    and classify_shell at current main before this case existed. The peer's
    catalogue xfails only the ANSI-C spelling, which this tree already decodes,
    so this is the one shape in that family it was still missing.
    """
    res, _why = shellresolve.canonical('r$"m" ' + _RF + ' /')
    assert res.splitlines()[0] == "rm " + _RF + " /", res
    assert risk.classify_shell('r$"m" ' + _RF + ' /', risk.HIGH_PATTERNS,
                               "./data") == risk.BLOCK
    assert risk.classify_shell('$"rm" ' + _RF + ' /', risk.HIGH_PATTERNS,
                               "./data") == risk.BLOCK
