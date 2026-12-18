"""A value he stated that did not land is said out loud, not only recorded.

The turn already called Store.stated_not_stored after extraction (agent.py
_memory_extract) and wrote an audit row and a trace when something was
missing. /audit lists the last fifteen rows, so it was inspectable on request -
but a dropped fact is exactly the thing he would not know to look for, and a
memory that quietly loses a date is the silence defect in the one place he
trusts most.

THE LINE NAMES THE PHRASE, NOT A COUNT (main 12-18, and this file was written
to the older rule until 12-19). A count told him something was lost and gave
him nothing to do about it; his own words back tell him what to say again. The
value is his, already in his own chat, so nothing new is disclosed - but it
still goes through Store.redact_text on the way out, because a line is written
to the messages table too, which is the same reason the audit row carries no
values. A count is the fallback for a value the phrase finder cannot place in
what he said.

Both halves are pinned: the phrase is what reaches him, and the phrase is the
REDACTED one rather than the raw text.

THE SCENARIO HAS TO BE A REAL LOSS (12-19). The first version of these tests
drove the extractor with a one-sentence message and an answer of NOTHING,
because that used to mean "the value was dropped". It does not any more: the
self-fallback from REG-612 (agent.py, auto_remember_self_fallback) writes his
own sentence when the extractor keeps nothing, so the fact lands, the gap is
empty, and the product is right to say nothing. The tests then asserted on a
sentence that the product had no reason to say. Nothing is deleted here: the
assertions are the same, and the setup now creates the state they describe -
two stated values where only one grounded fact is kept, so the other really is
missing.
"""
import asyncio

from test_core import make_app, run


# TWO STATED VALUES, ONE KEPT: the keeper must be grounded in his message, or
# the code rejects it (the words have to come from him) and the self-fallback
# stores the whole sentence instead.
LOST = "the plumber comes at 6pm sunday and the boiler service is on 3 march"
KEPT = "fact: the boiler service is on 3 march"


def _drive(tmp_path, said, extractor_reply, app_hook=None):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    if app_hook is not None:
        app_hook(app)

    async def extractor(text, one_thought=False):
        return {"content": extractor_reply}
    app._auto_remember_call = extractor
    app.cfg.auto_memory = True
    run(asyncio.wait_for(app._memory_extract(said, 1, False), timeout=25))
    srv.stop()
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_lost_value_is_named_not_counted(tmp_path):
    sent = _drive(tmp_path, LOST, KEPT)
    blob = " ".join(sent)
    assert "did not keep what you told me about" in blob, sent
    # the phrase, so he knows what to say again - a count would not
    assert "6pm" in blob, sent


def test_the_phrase_goes_out_through_redact_text(tmp_path):
    """The value is his, but the line is stored as well as sent: what reaches
    the messages table is the redacted text, not what he typed."""
    calls = []

    def spy(text):
        calls.append(str(text))
        return "[the value]"

    sent = _drive(tmp_path, LOST, KEPT,
                  app_hook=lambda app: setattr(app.store, "redact_text", spy))
    assert any("6pm" in c for c in calls), (
        "the phrase went out without passing through redact_text: %r" % calls)
    blob = " ".join(sent)
    assert "[the value]" in blob, sent
    assert "6pm" not in blob, (
        "the raw value reached him although redact_text had replaced it: %r"
        % blob)


def test_a_landed_value_says_nothing(tmp_path):
    """The keeper keeps what he said, so there is nothing missing to report."""
    sent = _drive(tmp_path, "the plumber comes at 6pm sunday",
                  "fact: the plumber comes at 6pm sunday")
    assert not any("did not keep" in b for b in sent), sent


def test_a_question_is_not_a_statement_that_was_lost(tmp_path):
    """He asked what he had for dinner and was told he had told us and it was
    dropped (12-19).

    The extraction's question gate is anchored at the first word, so a lead-in
    walked past it and the gap check ran on a question: "I did not keep what
    you told me about 'What did I have for dinner on 14'. Say it again and I
    will."
    """
    from solus.agent import _turn_is_a_question
    assert _turn_is_a_question("What did I have for dinner on 14 March 2024")
    assert _turn_is_a_question("hmm, what did I have for dinner on 14 March")
    assert _turn_is_a_question("dinner on 14 March 2024?")
    assert not _turn_is_a_question("dinner on 14 March 2024 was pasta")
    sent = _drive(tmp_path, "hmm, what did I have for dinner on 14 March 2024",
                  "NOTHING")
    blob = " ".join(sent)
    assert "did not keep what you told me" not in blob, sent
    assert "did not make it into memory" not in blob, sent
