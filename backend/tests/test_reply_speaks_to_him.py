"""A reply talks TO him, never about him in the third person.

Row 9 of the comparison (persona / style). The A4 parity failure measured a
reply that narrated its owner back at him; FRONT rule 3 already forbids it and
the failure happened anyway, which is what a prompt rule is worth on a free
model.

NO PEER HAS THIS GUARD, and this file says so rather than borrowing a name.
Read this pass: NousResearch/hermes-agent at HEAD - SOUL.md is loaded as
primary identity into the system prompt (agent/system_prompt.py:592, with
agent/prompt_refresh.py:4 and agent/context_file_sources.py:6 treating it as a
context file), which is a persona LOADER: it tells the model who it is, not
who it is speaking to. The only "third person" strings in that tree are a
research-paper-writing skill template about citation style. AstrBot's personas
and OpenClaw's SOUL handling are the same shape by the register. So the rule
below is ours, written because the capability is real.
"""


def _apply(text, kind="text"):
    from stick import outgoing
    return outgoing.apply(text, kind=kind)


def test_a_reply_that_calls_him_the_user_speaks_to_him_instead():
    out, ran = _apply("the user asked for the 6am one")
    assert out == "You asked for the 6am one", out
    assert "second_person" in ran, ran


def test_the_possessive_follows_the_same_rule():
    out, _ = _apply("Fine. the owner's flight is at nine")
    assert out == "Fine. Your flight is at nine", out


def test_a_third_party_pronoun_is_left_alone():
    """The guard does not rewrite a pronoun: "he" is a colleague as often as
    it is him, and a reply mangled by a guess is worse than the narration."""
    for text in ("He said the parcel arrives Tuesday",
                 "She wants the invoice resent"):
        out, ran = _apply(text)
        assert out == text, (text, out)
        assert "second_person" not in ran, ran


def test_a_card_is_not_rewritten():
    """A card carries a command that must reach him byte for byte."""
    out, ran = _apply("the user asked for the 6am one", kind="card")
    assert out == "the user asked for the 6am one", out
    assert "second_person" not in ran, ran


def test_the_narrating_opening_is_counted_when_the_turn_was_his():
    from stick import outgoing
    assert outgoing.third_person_opening(
        "He asked for the 6am one.", "i want the 6am one") == "He asked"
    # his message carries no first person, so "he" is somebody else
    assert outgoing.third_person_opening(
        "He asked for the 6am one.", "book the 6am one for Rahul") == ""
    assert outgoing.third_person_opening("Booked.", "i want the 6am one") == ""
