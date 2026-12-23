"""A rewrite of a transcript or a reply may not eat a number.

Measured 2026-12-18 on the Hinglish post-pass prototype: it rebuilt every token
from its letters, so "Remind me to call Suresh tomorrow at 7.40pm" came out as
"remind me to call suresh tomorrow at pm about the 4,850 rupee invoice". The
time he has to act on was gone, with no error and no trace, and the reply still
read like a normal reply.

The prototype was not shipped (docs/ASR-LOCAL.md, "The Hinglish post-pass: a
measured dead end"), but the hazard is not about that prototype. Every function
here rewrites words a person will act on, and the number is the part of a voice
note that becomes a wrong reminder, a wrong payment or a wrong call. So the
rule is a test on the functions that exist, not a note about one that does not.
"""
from stick import asr, translit, tts

# the sentence the hazard was measured on: a time, an amount and a name
REPLY = "Remind me at 7.40 to call Suresh about the 4,850 rupee invoice."


def test_speech_text_keeps_the_time_and_the_amount():
    """The words that go to synthesis: markup is stripped, numbers are not."""
    spoken = tts.speech_text(REPLY)
    assert "7.40" in spoken and "4,850" in spoken
    assert "Suresh" in spoken
    # and the guard that keeps a number from being summarised away still sees
    # it, so a reply carrying one is spoken whole rather than as a gist
    assert tts.has_words_that_matter(REPLY)


def test_a_devanagari_transcript_keeps_its_digits():
    """Devanagari in, Latin out - with the time still in it.

    The transliterator maps the script and folds the diacritics; a digit is
    neither, and a whisper that writes the time in Latin digits inside a
    Devanagari sentence is the ordinary case, not an edge one.
    """
    heard = "कल शाम को 7:40 बजे Suresh को फोन करना है"
    latin = translit.to_latin(heard)
    assert "7:40" in latin
    assert "Suresh" in latin


def test_join_seams_keeps_a_number_at_the_cut():
    """The seam joiner drops a repeated run, and the number inside it survives.

    A long note is cut mid-sentence, so the end of one piece and the start of
    the next repeat a word or three. Dropping the repeat must not take the
    time with it: this seam's overlap is the run holding "7.40".
    """
    joined = asr.join_seams(["remind me at 7.40 tomorrow",
                             "at 7.40 tomorrow call Suresh"])
    assert joined == "remind me at 7.40 tomorrow call Suresh"
    assert joined.count("7.40") == 1
    # a single repeated word is not a seam and is left alone, digits and all
    assert asr.join_seams(["at 7.40", "7.40 sharp"]) == "at 7.40 7.40 sharp"


def test_the_service_reply_is_taken_as_it_arrives():
    """The transcript from the endpoint is not reformatted on the way in."""
    text, why = asr._text_of(b'{"text": "  Remind me at 7.40 about 4,850  "}')
    assert why is None
    assert "7.40" in text and "4,850" in text


def test_a_token_holding_a_digit_is_never_rewritten():
    """The rule itself, stated where the next normaliser will look for it.

    A rewrite may change a word. A token with a digit in it is a value - a
    time, a price, a reference - and rewriting it is how the prototype lost
    "7.40". If a future pass over transcripts wants to touch one of these, it
    needs a reason and a test, not this one's silence.
    """
    kept = [t for t in REPLY.split() if any(c.isdigit() for c in t)]
    assert kept == ["7.40", "4,850"]
    for token in kept:
        assert any(c.isdigit() for c in tts.speech_text(token))
        assert translit.to_latin(token) == token
