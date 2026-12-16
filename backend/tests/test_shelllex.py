"""The ported shell lexer: what it reports, and the four cases that make it
worth having instead of a regex (Hermes' parser_budget._scan_shell)."""
from solus.shelllex import scan_shell


def spans(text, **kw):
    return list(scan_shell(text, **kw))


def test_quote_steps_carry_their_state():
    steps = spans('echo "a b" c')
    quotes = [s for s in steps if s[0] == "quote"]
    assert len(quotes) == 2
    # the space inside the quotes is a char read in the double-quote state
    inside = [s for s in steps if s[0] == "char" and s[3] == '"']
    assert inside, steps


def test_a_substitution_is_one_span_not_a_command():
    steps = spans("echo $(date) x", subst="u")
    subst = [s for s in steps if s[0] == "subst"]
    assert len(subst) == 1
    kind, i, j, quote = subst[0]
    assert "echo $(date) x"[i:j] == "$(date)"
    assert quote is None


def test_a_substitution_inside_double_quotes_is_found_with_q():
    assert [s for s in spans('echo "$(date)"', subst="q") if s[0] == "subst"]
    # and not when the caller did not ask for quoted substitutions
    assert not [s for s in spans('echo "$(date)"', subst="u") if s[0] == "subst"]


def test_a_quoted_paren_does_not_end_the_substitution():
    """The case that made a regex miss the command inside: `printf ')'`."""
    text = """echo "$(printf ')' ; echo hi)" """
    subst = [s for s in spans(text, subst="q") if s[0] == "subst"]
    assert len(subst) == 1, subst
    assert text[subst[0][1]:subst[0][2]] == "$(printf ')' ; echo hi)"


def test_an_unterminated_substitution_is_reported_not_guessed():
    text = 'echo "$(rm -x'
    steps = spans(text, subst="q", stop_unterminated=True)
    last = [s for s in steps if s[0] == "subst"]
    assert last and last[0][2] is None, steps
    # without stop_unterminated it falls through as plain characters
    assert not [s for s in spans(text, subst="q") if s[0] == "subst"]


def test_a_comment_is_skipped_without_reading_its_quotes():
    steps = spans("ls # it's rm -rf /\n", comments=True)
    assert [s for s in steps if s[0] == "comment"], steps
    # the apostrophe inside the comment is not a quote step
    assert not [s for s in steps if s[0] == "quote"], steps


def test_an_escaped_backtick_does_not_close_the_span():
    text = "echo `a\\`b`"
    subst = [s for s in spans(text, subst="u") if s[0] == "subst"]
    assert len(subst) == 1
    assert text[subst[0][1]:subst[0][2]] == "`a\\`b`"


def test_a_brace_expansion_is_a_span_when_asked_for():
    text = "echo ${HOME}"
    assert [s for s in spans(text, subst="u", brace=True) if s[0] == "subst"]
    assert not [s for s in spans(text, subst="u") if s[0] == "subst"]


def test_a_scan_that_spends_its_budget_raises():
    """The ceiling, deliberately spent. Their mechanism: a unit per lexed char
    against a per-call allowance, injectable so one scan can be bounded."""
    import pytest

    from solus.shelllex import ScanBudgetExceeded, scan_shell
    with pytest.raises(ScanBudgetExceeded):
        list(scan_shell("echo hello world", units=5))


