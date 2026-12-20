"""The downtime gap is validated once, and no consumer invents a figure (#297).

The bug was arithmetic on a value that was not a time: `alive_ts="1000"`
parses perfectly and means 1970, so the restart line told him "I was down for
20807 days 19 hours". Four consumers subtracted it independently - the restart
line, the boot trace, the interrupted-work notice and the no-interruption
branch - so the fix is one validated value at the input and None for unknown.

The cases here are the ones review named: a parseable but bogus epoch-like
value, a missing or unparseable one, NaN and infinity, a future pulse, and
valid short and long readings that must still produce the right figure.
"""
import time

import pytest

from solus import backonline
from solus.store import Store
from test_core import make_app, run


@pytest.mark.parametrize("bad", ["1000", 1000, "0", 0, "", None, "nonsense",
                                 float("nan"), float("inf"), -float("inf")])
def test_a_value_that_is_not_a_time_is_unknown(bad):
    assert backonline.gap_since(bad) is None


def test_a_future_pulse_is_unknown():
    """A pulse ahead of now is a clock problem, not a negative gap."""
    assert backonline.gap_since(time.time() + 3600) is None


def test_the_reason_a_gap_is_unknown_is_the_one_that_happened():
    """THREE REASONS, THREE SENTENCES (#297 review, second pass). Each value
    here is unreadable in a different way, and the line he reads names the one
    that happened: a stamp that is not a time, a stamp from before this box
    existed, a stamp ahead of this clock."""
    now = time.time()
    assert backonline.gap_reason(None, now=now) == "unreadable"
    assert backonline.gap_reason("nonsense", now=now) == "unreadable"
    assert backonline.gap_reason(0, now=now) == "unreadable"
    assert backonline.gap_reason(float("nan"), now=now) == "unreadable"
    # parsed fine, means 1970: a unit mistake, not a moment
    assert backonline.gap_reason("1000", now=now) == "implausible"
    # parsed fine, twelve years ago: readable and not believable
    assert backonline.gap_reason(now - 12 * 365 * 86400,
                                now=now) == "implausible"
    # parsed fine, in the future: a clock problem, and not age
    assert backonline.gap_reason(now + 3600, now=now) == "future"
    assert backonline.gap_reason(now - 90, now=now) == ""


def test_valid_readings_still_produce_their_figure():
    now = time.time()
    short = backonline.gap_since(now - 90, now=now)
    long = backonline.gap_since(now - 7 * 3600, now=now)
    assert short == pytest.approx(90)
    assert long == pytest.approx(7 * 3600)


def test_the_line_states_no_figure_when_the_gap_is_unknown():
    line = backonline.boot_line(0)
    assert "I was down for" not in line, line
    assert "days" not in line, line
    assert "no readable time" in line, line


def _boot_with(tmp_path, alive):
    """A boot on a given pulse, with work cut off so the notice path runs.

    The same shape as test_logging16's helper, with the pulse as a parameter:
    that file's fixture pins "1000" because it is testing the bogus case.
    """
    app, srv = make_app(tmp_path, [])
    app._boot_retry = 0
    app.store.kv_set("alive_ts", alive)
    app.store.kv_set("clean_exit", "0")
    app.store.task_create("Goa PDF", "b", origin_msg=5)
    sent = []

    # THE FAKE TRANSPORT TAKES EVERY KEYWORD THE SENDER USES (12-21). It was
    # cap(text, reply_to=None, buttons=None), and _say sends the restart line
    # with proactive=True - so on CI the send raised TypeError, the line never
    # reached `sent`, and this test read the cut-off notice instead and
    # failed. On the box it passed, which is the shape a test must never have:
    # green where it was looked at, red where the check runs. The keyword is
    # accepted now, so the line this test is about is the line it reads.
    async def cap(text, **kw):
        sent.append(text)
        return 9
    app.tg.send = cap
    run(app._boot_recovery())
    srv.stop()
    return "\n".join(sent)


def test_a_bogus_pulse_reaches_the_restart_line_without_a_figure(tmp_path):
    """The whole path, on the value that produced the 20807 days.

    NOT ABOUT THE CAUSE SENTENCE (12-21, second CI run). The first line here
    asserted the word "killed", which is the cause line and depends on what
    the record can read - on CI there is no service manager, so the sentence
    is "the record shows the exit and not who asked for it" and the assertion
    failed on a line this test is not about. The gap is what this case pins,
    so the assertions below are the gap's and nothing else's.
    """
    said = _boot_with(tmp_path, "1000")
    assert "days" not in said, said
    assert "20807" not in said, said
    assert "I was down for" not in said, said
    # AND THE LINE IT IS ABOUT IS THERE AT ALL: without the keyword above this
    # assertion is the one that reds, and it reds on the missing line rather
    # than on a figure - which is the difference between "the gap is unknown"
    # and "the sentence never arrived".
    assert "cannot say how long I was away" in said, said
    assert "too old to trust" in said, said


def test_a_valid_pulse_still_says_how_long(tmp_path):
    """The control: a real stamp of two hours ago still names the gap."""
    said = _boot_with(tmp_path, str(time.time() - 2 * 3600))
    assert "I was down for" in said, said
    assert "2 hours" in said, said
