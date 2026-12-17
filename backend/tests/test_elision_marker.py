"""The truncation marker cannot be imitated, and a copy is refused.

Ported from NousResearch/hermes-agent agent/compression_marker.py. Their
comment is the reason: the marker lands inside the model's own replayed tool
call, and the bare "...[truncated]" it replaced was imitated into new calls
and written to disk. Ours carries delimiters, an explicit "not original"
sentence and per-instance counts, so a copy is visibly wrong and stale, and
the module carries the matcher a boundary uses to refuse one.
"""

from solus import elide, tools


def test_the_marker_says_what_it_is_and_counts():
    out = elide.elide("x" * 500, 200)
    assert len(out) == 200
    assert "\u27eaSOLUS-ELISION:" in out and out.endswith("\u27eb")
    assert "NOT part of the original" in out
    assert "must never be reproduced" in out
    assert " of 500 chars" in out


def test_a_text_that_fits_is_untouched():
    assert elide.elide("short", 200) == "short"


def test_a_limit_too_small_for_the_marker_returns_the_marker_alone():
    out = elide.elide("x" * 500, 10)
    assert out.startswith("\u27eaSOLUS-ELISION:") and " of 500 chars" in out


def test_the_middle_elision_keeps_head_and_tail_and_the_counts():
    out = elide.elide_middle("A" * 100 + "B" * 100, 20, 20)
    assert out.startswith("A" * 20) and out.endswith("B" * 20)
    assert "160 of 200 chars" in out


def test_a_copied_marker_is_recognised():
    minted = elide.elide("y" * 400, 120)
    assert elide.contains_marker(minted)
    # a marker cut by a later boundary is still recognised
    assert elide.contains_marker(minted.split(" chars omitted")[0])
    assert not elide.contains_marker("a normal tool result")


def test_the_tool_truncation_carries_the_marker(tmp_path):
    """The wiring, driven rather than grepped: a tool preview over budget is
    cut with this marker, not with a bare [TRUNCATED] the model can copy into
    its next call."""
    class _Ctx:
        class store:
            @staticmethod
            def NOTHING():
                return "nothing"
        data_dir = str(tmp_path)
    out = tools._bounded_preview("z" * 5000, 400, app=None, kind="output")
    assert len(out) <= 420, len(out)
    assert elide.contains_marker(out), out[:200]
    assert "[TRUNCATED]" not in out
