"""A stream that reasons forever is abandoned, not waited out.

Live 12-15, twice on the same rig: a merged front turn opened a stream, the
provider sent 782 then 1616 reasoning chunks, zero content deltas and zero
tool calls, and at 60 seconds the user had nothing but a stall notice. The
connection was fine; the model was thinking and never spoke.

The rule is counted on what the stream produced, not on wall time alone: a
slow answer is still an answer, and cutting it would throw away work.
"""
from stick.llm import no_content_cut


def test_the_captured_run_is_cut_at_the_cap():
    # the real shape: nothing but reasoning, 60 seconds in
    assert no_content_cut(light=False, background=False, started=0.0,
                          now=60.0, n_content=0, n_calls=0, cap=28.0)


def test_it_is_not_cut_before_the_cap():
    assert not no_content_cut(light=False, background=False, started=0.0,
                              now=20.0, n_content=0, n_calls=0, cap=28.0)


def test_slow_content_is_never_cut():
    # one content delta after 20s, still going at 40s: answering, keep it
    assert not no_content_cut(light=False, background=False, started=0.0,
                              now=40.0, n_content=1, n_calls=0, cap=28.0)


def test_a_tool_call_is_an_answer():
    assert not no_content_cut(light=False, background=False, started=0.0,
                              now=40.0, n_content=0, n_calls=1, cap=28.0)


def test_background_and_light_lanes_are_left_alone():
    assert not no_content_cut(light=False, background=True, started=0.0,
                              now=600.0, n_content=0, n_calls=0, cap=28.0)
    assert not no_content_cut(light=True, background=False, started=0.0,
                              now=600.0, n_content=0, n_calls=0, cap=28.0)
