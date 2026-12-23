"""Row 17: a second look at the turn that just closed.

A correction becomes ONE tentative preference carrying the message it came
from; small talk proposes nothing; a proposal resting on words he never said is
refused; a slow or failing review cannot delay, change or break anything; and a
cooling light model costs zero calls. Every one of these is red on main, where
stick/turnreview.py does not exist.
"""

import asyncio
import time

from stick import turnreview
from stick.store import Store


class Fake:
    """A model that answers with one canned line and counts its calls."""

    def __init__(self, reply="NOTHING", delay=0.0, raises=None):
        self.reply, self.delay, self.raises = reply, delay, raises
        self.calls = []

    async def __call__(self, messages):
        self.calls.append(messages)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises:
            raise self.raises
        return self.reply


def _turn(st, said, reply="Got it.", session="chat"):
    mid = st.add_message(session, "user", said)
    st.add_message(session, "assistant", reply)
    return mid


def _mem(st):
    return st.db.execute(
        "SELECT id, kind, text, status, source, source_message_id"
        " FROM memory ORDER BY id").fetchall()


def _review(st, chat, **kw):
    return asyncio.run(turnreview.review(store=st, chat=chat, **kw))


def test_a_correction_becomes_one_tentative_preference_with_its_source(tmp_path):
    st = Store(str(tmp_path))
    mid = _turn(st, "don't send me long answers",
                "Sorry - here it is in two lines.")
    chat = Fake("preference: he wants short answers\n"
                "quote: don't send me long answers")
    got = _review(st, chat, now=1000.0)
    rows = _mem(st)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["status"] == "tentative"       # never confirmed by this path
    assert row["kind"] == "preference"
    assert row["source"] == "review"
    assert row["source_message_id"] == mid    # the message it rests on
    assert "short answers" in row["text"]
    assert len(chat.calls) == 1
    assert got and got["id"] == row["id"]


def test_small_talk_proposes_nothing(tmp_path):
    st = Store(str(tmp_path))
    _turn(st, "nice weather today", "It is.")
    chat = Fake("NOTHING")
    assert _review(st, chat, now=1000.0) is None
    assert _mem(st) == []
    assert len(chat.calls) == 1


def test_a_proposal_resting_on_words_he_never_said_is_refused(tmp_path):
    st = Store(str(tmp_path))
    _turn(st, "don't send me long answers")
    chat = Fake("preference: he hates email\nquote: I hate email")
    seen = []
    assert _review(st, chat, now=1000.0, trace=lambda e, **k: seen.append(e)) \
        is None
    assert _mem(st) == []
    assert "turn_review_ungrounded" in seen


def test_a_secret_shaped_proposal_is_refused(tmp_path):
    st = Store(str(tmp_path))
    _turn(st, "my key is sk-abcdef1234567890abcdef")
    chat = Fake("preference: his key is sk-abcdef1234567890abcdef\n"
                "quote: my key is sk-abcdef1234567890abcdef")
    assert _review(st, chat, now=1000.0) is None
    assert _mem(st) == []


def test_a_slow_review_gives_up_and_writes_nothing(tmp_path):
    st = Store(str(tmp_path))
    _turn(st, "don't send me long answers")
    chat = Fake("preference: he wants short answers\n"
                "quote: don't send me long answers", delay=0.5)
    t0 = time.time()
    assert _review(st, chat, now=1000.0, timeout=0.05) is None
    took = time.time() - t0
    assert took < 0.4, took                    # it did not wait out the model
    assert _mem(st) == []


def test_a_failing_review_raises_nothing(tmp_path):
    st = Store(str(tmp_path))
    _turn(st, "don't send me long answers")
    chat = Fake(raises=RuntimeError("provider down"))
    assert _review(st, chat, now=1000.0) is None
    assert _mem(st) == []


def test_a_cooling_light_model_costs_zero_calls(tmp_path):
    st = Store(str(tmp_path))
    _turn(st, "don't send me long answers")
    chat = Fake("preference: he wants short answers\n"
                "quote: don't send me long answers")
    assert _review(st, chat, now=1000.0, light_ready=False) is None
    assert chat.calls == []                    # not one call, not a failed one
    assert _mem(st) == []


def test_a_quiet_turn_is_not_reviewed_twice(tmp_path):
    st = Store(str(tmp_path))
    _turn(st, "don't send me long answers")
    chat = Fake("preference: he wants short answers\n"
                "quote: don't send me long answers")
    assert _review(st, chat, now=1000.0) is not None
    # the turn closes again (a reminder fired, a task folded back) with his
    # last message unchanged: same words, so no second call
    st.add_message("chat", "assistant", "Here is your reminder.")
    assert _review(st, chat, now=2000.0) is None
    assert len(chat.calls) == 1
    assert len(_mem(st)) == 1


def test_the_review_is_rate_limited(tmp_path):
    st = Store(str(tmp_path))
    _turn(st, "don't send me long answers")
    chat = Fake("preference: he wants short answers\n"
                "quote: don't send me long answers")
    assert _review(st, chat, now=1000.0) is not None
    _turn(st, "and keep the tone light")
    assert _review(st, chat, now=1000.0 + 10) is None      # inside the window
    assert len(chat.calls) == 1
    assert _review(st, chat, now=1000.0 + turnreview.MIN_INTERVAL + 1) is None
    assert len(chat.calls) == 2                            # the window opened


def test_a_closed_turn_starts_a_review(tmp_path):
    """The seam: _end_turn is where the turn is over, so that is where the
    second look is fired."""
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.cfg.auto_memory = True      # the switch the review lives under
    seen = []
    app._spawn_turn_review = lambda: seen.append(1)
    app._end_turn(4242, time.time())
    assert seen == [1]
    srv.stop()


def test_the_review_is_scheduled_not_awaited(tmp_path):
    """A slow review must not hold the turn it belongs to."""
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    app.cfg.auto_memory = True

    async def slow(messages):
        await asyncio.sleep(0.3)
        return "NOTHING"

    app._turn_review_call = slow

    async def go():
        app.store.add_message("chat", "user", "don't send me long answers")
        app.store.add_message("chat", "assistant", "ok")
        t0 = time.time()
        app._spawn_turn_review()
        took = time.time() - t0
        await asyncio.sleep(0.02)
        return took

    took = asyncio.run(go())
    assert took < 0.1, took
    srv.stop()


def test_the_agent_asks_the_chain_before_it_calls(tmp_path):
    """The cooling pre-check is the chain's own question, asked without a
    call: an empty chain is False, and a chain with a provider is True."""
    from test_core import make_app
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    assert app.llm.light_ready() is True
    app.llm._available = lambda **kw: []
    assert app.llm.light_ready() is False
    srv.stop()
