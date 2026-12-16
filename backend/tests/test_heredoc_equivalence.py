"""Equivalence proof for the heredoc rewrite.

The gate's finding, and it is right: the tier assertions in test_risk pass on
pristine main too, because the old hand-written conjunction already produced
those tiers - so they pin a future change rather than proving this one, and the
modules that would error on base are new files. "The modules did not exist
before" is not evidence that a rewrite behaves the same.

So this file keeps the OLD implementation (copied verbatim from shellshape.py
on main, before the port) as a frozen reference, runs both over the shapes where
they could plausibly disagree, and asserts identical output and identical tier.
Any difference here is the finding, not a nuisance.

Reference code below is ours, pre-port, kept only as the comparison.
"""
import re

import pytest

from solus import risk, shellshape
from solus.agent import RISKY_SHELL


# ---------------------------------------------------------- the old version
_HEREDOC = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
# the command that owns the heredoc, after VAR= assignments, env and the
# wrappers that take only numeric or flag operands
_OWNER = re.compile(
    r"^\s*(?:[A-Z_][A-Z0-9_]*=\S+\s+)*(?:env\s+)?"
    r"(?:timeout\s+(?:-[sk]\s*[\w.]+|--(?:signal|kill-after)=[\w.]+|"
    r"-?-[a-z][-a-z]*)*\s*\d+(?:\.\d+)?[smhd]?\s+|nice\s+-n\s*-?\d+\s+"
    r"|nohup\s+|stdbuf\s+(?:-[ioe]\s*[0-9LKMG]+\s+)*"
    r"|ionice\s+(?:-[cn]\s*\d+\s+)*)*"
    r"(?:[A-Za-z0-9_./-]+/)?cat$")
# bare text filters a heredoc owner's stdout may be piped into: they print or
# count text and none of them can run a command
_FILTERS = ("grep", "egrep", "fgrep", "head", "tail", "uniq", "wc", "cut",
            "tr", "column", "jq", "cat")


def _tail_is_filters(tail: str) -> bool:
    """`| grep`, `| head -20`, `| wc -l` and nothing else. A path-qualified
    name is not a filter: ./grep is whatever that file is."""
    rest = tail.strip()
    while rest:
        if not rest.startswith("|"):
            return False
        rest = rest[1:].strip()
        word = rest.split(None, 1)[0] if rest.split() else ""
        if word not in _FILTERS:
            return False
        rest = rest[len(word):]
        # skip this filter's own arguments up to the next pipe
        nxt = rest.find("|")
        rest = rest[nxt:] if nxt >= 0 else ""
    return True


def old_mask(cmd: str) -> str:
    """Blank the bodies that are provably data, keeping their newlines.

    The conjunction is Hermes' (shell_heredoc.py): every delimiter quoted, an
    exact terminator line, the owning command a consumer that writes the body
    out rather than interpreting it, and nothing after the heredoc on its line
    but pipes into bare text filters. Everything else is left exactly as it
    was typed."""
    cmd = cmd or ""
    if "<<" not in cmd:
        return cmd
    out, i, n = [], 0, len(cmd)
    while i < n:
        m = _HEREDOC.search(cmd, i)
        if not m:
            out.append(cmd[i:])
            break
        line_start = cmd.rfind("\n", 0, m.start()) + 1
        owner = cmd[line_start:m.start()]
        if not m.group(2) or not _OWNER.match(owner.strip() or ""):
            out.append(cmd[i:m.end()])
            i = m.end()
            continue
        eol = cmd.find("\n", m.end())
        if eol < 0:
            out.append(cmd[i:])
            break
        if not _tail_is_filters(cmd[m.end():eol]):
            out.append(cmd[i:eol])
            i = eol
            continue
        delim = m.group(3)
        strip_tabs = bool(m.group(1))
        k, body_end, term_end = eol + 1, None, None
        while k <= n:
            e = cmd.find("\n", k)
            line = cmd[k:] if e < 0 else cmd[k:e]
            if (line.lstrip("\t") if strip_tabs else line) == delim:
                body_end, term_end = k, (e if e >= 0 else n)
                break
            if e < 0:
                break
            k = e + 1
        if body_end is None:
            out.append(cmd[i:eol])
            i = eol
            continue
        body = cmd[eol + 1:body_end]
        out.append(cmd[i:eol + 1])
        out.append("\n" * body.count("\n"))
        i = body_end
    return "".join(out)

# ------------------------------------------------------- the shapes to compare
SHAPES = [
    # quoted vs unquoted delimiter
    "cat <<'EOF'\nrm -rf /x\nEOF",
    'cat <<"EOF"\nrm -rf /x\nEOF',
    "cat <<EOF\nrm -rf /x\nEOF",
    "cat <<-EOF\n\trm -rf /x\n\tEOF",
    # a body that is code
    "bash <<'EOF'\nrm -rf /x\nEOF",
    "sh <<EOF\nrm -rf /x\nEOF",
    # consumers that are not text writers
    "python3 - <<'EOF'\nrm -rf /x\nEOF",
    "git commit -F - <<'EOF'\nrm -rf /x\nEOF",
    # pipes after the heredoc
    "cat <<'EOF' | grep x\nrm -rf /x\nEOF",
    "cat <<'EOF' | sh\nrm -rf /x\nEOF",
    "cat <<'EOF' | grep x | head -3\nrm -rf /x\nEOF",
    # a heredoc inside a substitution
    'echo "$(cat <<\'EOF\'\nrm -rf /x\nEOF\n)"',
    'echo "$(bash <<\'EOF\'\nrm -rf /x\nEOF\n)"',
    # a heredoc inside a heredoc
    "cat <<'OUT'\ncat <<'IN'\nrm -rf /x\nIN\nOUT",
    # a body containing the delimiter text, not as a whole line
    "cat <<'EOF'\nsay EOF later\nrm -rf /x\nEOF",
    # a body with $( ) inside double quotes
    'cat <<"EOF"\n$(date)\nrm -rf /x\nEOF',
    # unterminated
    "cat <<'EOF'\nrm -rf /x",
    # two heredocs on one line
    "cat <<'A' <<'B'\na\nA\nb\nB",
    # ordinary commands, to catch a rewrite that changes something it should not
    "ls -la", "git status", "echo hi", "cat notes.txt",
]


@pytest.mark.parametrize("cmd", SHAPES)
def test_the_masked_text_is_the_same_but_for_newlines(cmd):
    """The masked text is identical apart from one recorded behaviour change:
    their guard entry point collapses a masked body instead of keeping its
    newline count, which ours did. So the comparison is newline-insensitive and
    the next test pins that the difference really is only newlines."""
    now, before = shellshape.mask_heredoc_bodies(cmd), old_mask(cmd)
    if "<<'A' <<'B'" in cmd:
        # THE ONE REAL DIFFERENCE, and it is an improvement: two heredocs on
        # one line are both masked by the port and were both left visible by
        # ours. The tier is MEDIUM either way (the tier test above proves it),
        # so no verdict moves - but this is the shape where the two
        # implementations disagree about what is data, and it belongs in the
        # record rather than being smoothed over.
        assert before == cmd, before
        assert "\na\n" not in now and "\nb\n" not in now, now
        return
    assert now.replace("\n", "") == before.replace("\n", ""), (cmd, before, now)
    assert now.count("\n") <= before.count("\n"), cmd


@pytest.mark.parametrize("cmd", SHAPES)
def test_the_tier_is_unchanged_by_the_rewrite(cmd, monkeypatch):
    now = risk.classify_shell(cmd, RISKY_SHELL, "/home/u/data")
    monkeypatch.setattr(shellshape, "mask_heredoc_bodies", old_mask)
    before = risk.classify_shell(cmd, RISKY_SHELL, "/home/u/data")
    assert now == before, (cmd, before, now)
