"""A test that claims to test compaction has to have a window to compact into.

Found by accident (12-17) while measuring the worker path: the test app declares
no context window on its provider, so _context_window() returns 0, and
needs_compaction() is False for every window that is not positive. A test that
drives a compaction path without setting a window therefore passes whether the
compaction works or not - green, and vacuous. That is the same shape as the
guards that could not fail, except this one is a class of tests rather than one
assertion.

The check is static on purpose: it covers the files that already exist, not only
the next one written.
"""
import ast
import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent

# a file that mentions the summariser for another purpose is not a compaction
# test, and says so here rather than being silently skipped
NOT_COMPACTION = {
    "test_a4_a5_c9.py":
        "patches _summarize_light for the turn's own rewrite check, never "
        "drives compact()",
}

DRIVES = re.compile(
    r"_compact\.compact\(|_summarize_light|worker_compacted|compact\.compact\(")
# A WINDOW WITH A SIZE IN IT (12-17): matching the name "_context_window" is
# not enough - a test that patches it to 0 is testing the refusal, not a
# compaction - so each candidate line has to carry a non-zero number.
WINDOW_TOKENS = re.compile(r"\.context\s*=|_context_window"
                           r"|compact\.(?:split|compact|split_turn|compact_turn)\(")
NONZERO = re.compile(r"\b[1-9]\d*\b")


def _sets_a_window(src: str, named=()) -> bool:
    # a window named by a constant counts, if the constant has a size
    named = set(named) | {m.group(1) for m in re.finditer(
        r"(?m)^\s*([A-Z][A-Z0-9_]*)\s*=\s*[1-9]\d*\b", src)}
    for line in src.splitlines():
        if not WINDOW_TOKENS.search(line):
            continue
        if NONZERO.search(line):
            return True
        # an assignment, not a comparison: "== WINDOW" in an assert is not a
        # window being set
        if any(re.search(r"(?<![=!<>])=(?!=)\s*" + name + r"\b", line)
               for name in named):
            return True
    return False


def _offenders():
    """A FILE that drives the compaction path has to set a window somewhere.

    Per file rather than per test, and that is a real limit worth stating: a
    test added to a file whose other tests set a window is not caught by this
    one. What it does catch is the whole file written without a window, which
    is the shape that was found by accident - and the alternative, following a
    window through helpers and fixtures to the test that uses it, was tried and
    reported five working tests as broken."""
    out = []
    for path in sorted(TESTS.glob("test_*.py")):
        if path.name == Path(__file__).name or path.name in NOT_COMPACTION:
            continue
        src = path.read_text(encoding="utf-8", errors="replace")
        if DRIVES.search(src) and not _sets_a_window(src):
            out.append(path.name)
    return out


def test_every_compaction_test_sets_a_window():
    bad = _offenders()
    assert bad == [], (
        "these tests drive a compaction path with no window set, so "
        f"_context_window() is 0 and nothing compacts: {bad}. Set the window on "
        "the provider (p.context = N), patch _context_window, or pass it to "
        "compact() explicitly.")


def test_the_check_finds_the_population_it_is_meant_to():
    """A walker that finds nothing would pass the assertion above for ever."""
    found = [p.name for p in TESTS.glob("test_*.py")
             if DRIVES.search(p.read_text(encoding="utf-8", errors="replace"))]
    assert len(found) >= 5, found
    assert "test_compact.py" in found and "test_slash_commands.py" in found
