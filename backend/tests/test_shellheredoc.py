"""The ported heredoc conjunction and quoted-newline masker (Hermes
approval/detection/shell_heredoc.py and quoted_newlines.py at f5d5b38)."""
from solus import shellquotes, shellshape


def masked(cmd):
    return shellshape.mask_heredoc_bodies(cmd)


def test_a_data_body_is_masked_and_a_script_body_is_not():
    """The conjunction: a quoted delimiter, an exact terminator, a consumer
    that writes the body out, and nothing after it but text filters."""
    assert "rm -rf" not in masked("cat <<'EOF'\nrm -rf /x\nEOF")
    for keep in ("bash <<'EOF'\nrm -rf /x\nEOF",
                 "python3 - <<'EOF'\nrm -rf /x\nEOF",
                 "git commit -F - <<'EOF'\nrm -rf /x\nEOF"):
        assert "rm -rf" in masked(keep), keep


def test_an_unquoted_delimiter_is_never_masked():
    """An unquoted delimiter still expands, so the body is not inert."""
    assert "rm -rf" in masked("cat <<EOF\nrm -rf /x\nEOF")


def test_a_pipe_into_a_text_filter_still_masks_and_into_a_shell_does_not():
    assert "rm -rf" not in masked("cat <<'EOF' | grep x\nrm -rf /x\nEOF")
    assert "rm -rf" in masked("cat <<'EOF' | sh\nrm -rf /x\nEOF")


def test_a_quoted_newline_is_data():
    """A raw newline inside quotes is data to the shell, but a flat
    command-position scan reads every newline as a command start - which is
    how a commit message whose second line began with a dangerous word tripped
    the blocklist."""
    assert "\n" not in shellquotes._mask_quoted_newlines(
        'git commit -m "a\nsudo reboot"')


def test_a_substitution_inside_double_quotes_keeps_its_newline():
    """Their recursion rule: a $( ) inside double quotes is EXECUTABLE, so its
    newline is a command boundary and must survive masking."""
    assert "\n" in shellquotes._mask_quoted_newlines(
        'echo "$(grep x f\nreboot)"')

def test_a_masked_body_keeps_its_newlines():
    """The body's text goes; its shape stays.

    The peer collapses it because their scanner is a regex and a long
    whitespace run makes `\\s*` backtrack quadratically; ours is a lexer, so
    that cost is not there. Main's hand-written masker kept the newlines and
    that is the behaviour we want: a mask that shifts line numbers would move
    every line-numbered check downstream without saying so.
    """
    cmd = "cat <<'EOF'\na\nb\nc\nEOF\n"
    out = masked(cmd)
    assert "\na\n" not in out, out
    assert out.count("\n") == cmd.count("\n"), (out, cmd)
