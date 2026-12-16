"""The rolling summary's length cap, and what it used to eat.

Measured before this file existed: a model summary longer than summary_cap
was sliced at exactly the cap, mid-word, so the newest sentence - the one
most likely to be what he just said - vanished with no trace. And because
enforce_verbatim appends its "Kept exactly:" line to the END of the text
while the cap sliced the FRONT, the guard whose whole job is restoring
dropped numbers was the first casualty of the length limit.

The model output here is scripted: the model's own tendency is unmeasured.
What is measured is the cap and the guards around it.
"""

ASK = "the booking ref is QX7741"
FILLER = "he talked about the weather and the news for a while. "


def _app(tmp_path, replies):
    from tests.test_core import make_app
    app, srv = make_app(tmp_path, replies)
    app.cfg.history_messages = 2
    app.cfg.summary_cap = 600
    return app, srv


def _fill(app):
    # the ask goes in first so the fold actually reads it: the newest
    # messages are the verbatim tail and are never folded
    app.store.add_message("chat", "user", ASK)
    for i in range(40):
        app.store.add_message("chat", "user" if i % 2 == 0 else "assistant",
                              f"filler {i} about the weather")
    app.store.add_message("chat", "user", "and the pickup time?")
    app.store.add_message("chat", "assistant", "Noted.")


def test_a_summary_over_the_cap_says_it_was_cut(tmp_path):
    from tests.test_core import run
    long_summary = (FILLER * 40) + "Only book if it is under 4000 rupees."
    app, srv = _app(tmp_path, [{"content": long_summary}])
    try:
        _fill(app)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert len(text) <= app.cfg.summary_cap, len(text)
        assert "cut at the cap" in text, \
            "the summary was truncated and did not say so"
    finally:
        srv.stop()


def test_the_verbatim_line_survives_the_cap(tmp_path):
    """enforce_verbatim restores a dropped code; the cap must not then eat
    the line that restored it."""
    from tests.test_core import run
    long_summary = FILLER * 40          # no QX7741 anywhere in it
    app, srv = _app(tmp_path, [{"content": long_summary}])
    try:
        _fill(app)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert "Kept exactly:" in text, "the guard's line was cut away"
        assert "QX7741" in text, "the restored code did not survive"
        assert len(text) <= app.cfg.summary_cap, len(text)
    finally:
        srv.stop()


def test_a_short_summary_is_not_marked(tmp_path):
    from tests.test_core import run
    app, srv = _app(tmp_path, [{"content":
        "He gave the booking ref QX7741 and asked for it to be kept."}])
    try:
        _fill(app)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert "cut at the cap" not in text
        assert text.startswith("He gave the booking ref")
    finally:
        srv.stop()


def test_the_cut_lands_on_a_word_boundary(tmp_path):
    from tests.test_core import run
    long_summary = " ".join(f"word{i}" for i in range(400))
    app, srv = _app(tmp_path, [{"content": long_summary}])
    try:
        _fill(app)
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        body = text.split("\n(cut at the cap")[0]
        last = body.split()[-1]
        assert last in long_summary.split(), f"cut mid-word: {last!r}"
    finally:
        srv.stop()


def test_the_digest_path_is_capped_too(tmp_path):
    """The cap applies to what is stored, not to the branch that produced
    it: a previous summary longer than the cap, and a model reply too short
    to use, used to hand the digest's output back over the cap with no
    marker."""
    from tests.test_core import run
    app, srv = _app(tmp_path, [{"content": "ok"}])
    try:
        _fill(app)
        # a stored summary longer than the cap, as lowering the cap leaves
        app.store.chat_summary_set("x" * 1500, 1, "chat")
        assert run(app._roll_summary()) is True
        text = app.store.chat_summary()["text"]
        assert len(text) <= app.cfg.summary_cap, len(text)
        # the head is bounded by the cap now, so the digest fits without
        # being cut - and it still carries his lines rather than coming back
        # as the previous summary's tail alone
        assert "- " in text, text[:120]
        assert "cut at the cap" not in text or len(text) <= app.cfg.summary_cap
    finally:
        srv.stop()


def test_a_guard_line_longer_than_the_cap_says_it_was_cut(tmp_path):
    from solus.agent import GUARD_CUT_MARK, _keep_guard_line
    guard = "Kept exactly: " + ", ".join(f"QX{i:04d}" for i in range(60))
    out = _keep_guard_line(guard, 200)
    assert len(out) <= 200, len(out)
    assert out.endswith(GUARD_CUT_MARK), out[-60:]


def test_the_guard_marker_has_a_space_before_it(tmp_path):
    from solus.agent import GUARD_CUT_MARK, _keep_guard_line
    guard = "Kept exactly: " + ", ".join(f"QX{i:04d}" for i in range(60))
    out = _keep_guard_line(guard, 200)
    assert out.endswith(" " + GUARD_CUT_MARK), repr(out[-50:])


def test_the_digest_head_does_not_open_mid_word(tmp_path):
    from solus.agent import _digest_rows
    prev = ("alpha bravo charlie delta echo foxtrot golf hotel india juliet "
            "kilo lima mike november oscar papa quebec")
    rows = [{"id": 1, "role": "user", "content": "one of his lines"}]
    for cap in (40, 44, 48, 52, 56, 60, 64):
        out = _digest_rows(prev, rows, cap=cap)
        first = out.splitlines()[0]
        assert first.split()[0] in prev.split(), \
            f"at cap {cap} the head opens mid-word: {first!r}"


def test_a_head_whose_first_space_is_past_half_way_is_left_whole(tmp_path):
    """The deliberate exception, pinned so it cannot be turned off by
    accident: the opening is trimmed forward to a word boundary only when
    that boundary is inside the first half. On a head that is one very long
    token, trimming would gut it, so it is left as it is and may still open
    mid-word - the guard against a worse outcome, not an oversight."""
    from solus.agent import _digest_rows
    prev = "a" * 40 + " tail word here"      # first space is past half way
    rows = [{"id": 1, "role": "user", "content": "his line"}]
    out = _digest_rows(prev, rows, cap=60)
    first = out.splitlines()[0]
    # left whole: the slice was not trimmed forward, because the only
    # boundary it could trim to is past half way and trimming there would
    # gut the head
    assert first == prev[-30:], repr(first)
