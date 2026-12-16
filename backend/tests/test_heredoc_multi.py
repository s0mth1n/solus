"""More than one heredoc on a line is still heredoc bodies.

mask_heredoc_bodies blanks the bodies that are provably data. A line can open
two of them - `cat <<'A' <<'B'` feeds the first body and then the second to the
same cat - and both are left as typed, so their text is scored as if it were
shell. A body containing `rm -rf` makes a document being printed look like a
delete.

Severity, honestly: this fails closed. The command is carded when it need not
be, so it costs approvals rather than safety. It is still wrong, and it is in
the function the whole heredoc port is about.
"""
from solus import shellshape


def test_two_heredocs_on_one_line_are_both_masked():
    cmd = "cat <<'A' <<'B'\nrm -rf /x\nA\nrm -rf /y\nB\n"
    out = shellshape.mask_heredoc_bodies(cmd)
    assert "rm -rf /x" not in out, out
    assert "rm -rf /y" not in out, out


def test_one_heredoc_still_masks():
    out = shellshape.mask_heredoc_bodies("cat <<'A'\nrm -rf /x\nA\n")
    assert "rm -rf /x" not in out, out
