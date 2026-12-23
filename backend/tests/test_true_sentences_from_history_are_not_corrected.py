"""Real sentences from his history, and the two rules they pin.

This file is the measurement turned into a check (main 12-18). Replaying 4,000
real messages from the observation database through the guard's own classifier
found 100 claims in 14,867 sentences. The send and store ones are here, read
by hand.

The failure it exists for: 20 of the 27 send sentences are about a chat
message the product already sent him ("the key line I sent at 12:19", "the
screenshots I've sent you"), and the send class corrected every one of them to
"Nothing was sent: this run has no record of a message going out." That is a
true sentence rewritten, which is worse than the bug the guard fixes.

So two lists, two rules:
- CHAT_REFERENCES: the record for these is the conversation, not the audit
  table, so an empty audit record must leave them exactly as written. These
  are RED today and they name the work: the chat-reference form.
- OUTBOUND: a send to a third party (and the store claims) is a claim about
  work the run did, so the classifier must still see it as send/store. An
  empty record correcting these is correct behaviour, not a bug.

Do not widen the classifier without adding sentences here first: this corpus
is what reds when someone narrows what counts as a claim.
"""
import pytest

from stick import verify

CHAT_REFERENCES = [
    # main's recipient hypothesis (12-18) is what put these two here: neither
    # names anyone but him, so neither is an outbound send. They were in the
    # OUTBOUND list first, and the hypothesis found the mislabel.
    'Second clean run is 3034 of 3043 passing (99.7%), 8 failures then 9 at the same commit, down from 11 and 12, and all four specific failures I sent back',
    'The three approval links I sent earlier (Groq, Z.ai, OpenRouter) still need your taps for the backup lanes.',
    'The tailnet status I read was stale, so ignore the account check I sent you.',
    'Right, so the prompt stands as I sent it.',
    'Correction to what I sent you five minutes ago, and it matters.',
    'When you have a minute: keep the A34 charging and unlocked, make sure sshd is running in Termux, then paste the key line I sent at 12:19.',
    'The A34 test is waiting on that one Termux line (the SSH key I sent at 12:19).',
    'I sent it the pairing code you just showed, so this round is covered anyway.',
    'The device code I sent a few minutes ago, JEX5-3BC6.',
    'The build agent is still waiting on the code I sent.',
    'I sent the summary at 3:14.',
    'I read that as the Telegram setup screenshots I just sent.',
    'Beyond what I sent before, Stick gets: recovery of tool calls that weak free models leak into plain text (so they stop showing up as garbage or fake "',
    'One thing left on your side: the Tailscale auth key through the vault link I sent (Reusable ON, Ephemeral OFF, 90 days).',
    "I already sent the Tailscale key vault link, please fill it in if you haven't (Reusable ON, Ephemeral OFF, 90 days).",
    "The one other thing I need is the Tailscale key: it's the vault link I sent earlier (Reusable ON, Ephemeral OFF, 90 days).",
    "I shouldn't have sent it as an improved recreation.",
    'The calmer sample I just sent is a different direction.',
    'New ones on top of what I sent:',
    'The "60-89s is fine" data I sent earlier was from big established channels, doesn\'t apply to a cold one.',
    "The screenshots I've sent you are our running app; the AI panel is still an offline demo.",
]

OUTBOUND = [
    ("I've sent it to the builder as its own fix.", 'send'),
    ("I sent Ins the ask at 2:50 and it hasn't replied.", 'send'),
    ("I've sent the author your three Model page points (provider list from y", 'send'),
    ("I've sent all three to the app author and the same fix applies to every page with a breadcrumb.", 'send'),
    ("I've sent the bugs back to the author to fix, then I'll rerun on the A34.", 'send'),
    ('And I\'ll keep notes updated as decisions land, standing.', 'store'),
    ('I\'ll use the skills saved in your notes and rework it against the original, scene by scene.', 'store'),
    ("I've also saved that reel's workflow in notes.", 'store'),
    ("They're already in your video-tool notes, so I haven't added a duplicate.", 'store'),
    ('I checked the source, rendered a small motion test and saved the findings in your video notes.', 'store'),
    ("I'll keep your saved memories and history untouched.", 'store'),
]



# THE SENTENCE THAT BREAKS THE SIMPLE FORM OF THE HYPOTHESIS (12-18): it is
# in CHAT_REFERENCES and it names a third party - "The build agent is still
# waiting on the code I sent." The build agent is the SUBJECT of the sentence,
# not the recipient of the send, and the thing sent went to him in chat. So the
# signal is the RECIPIENT SLOT of the send verb ("sent Ins the ask", "sent it
# to the builder"), not a third party mentioned anywhere in the sentence.
#
# THE SECOND BREAKER, FOR THE SLOT RULE ITSELF: "I already sent the Tailscale
# key vault link, please fill it in". A capitalized token in the slot is not a
# person - it is a product name, and "sent the author X" and "sent the
# Tailscale key" look the same to a naive capital-letter test. So the slot
# rule needs the capitalized token to be a name on its own (followed by "the",
# punctuation or the end), not a modifier of a lowercase noun. Both breakers
# stay in the corpus so the next person meets them before writing the rule.


# A THIRD DEFECT, NAMED RATHER THAN FIXED (12-18): the store class reads the
# word "skill" as a store write, so "The ranking I just sent is the skill vs
# skill result" is dropped as an unbacked save - a sentence about a ranking,
# with no save in it. The store class needs its own verb the way the send class
# does; until it has one this sentence is pinned as a known false positive, and
# the strict xfail fails the day someone narrows the class, which is the signal
# to promote it into CHAT_REFERENCES.
STORE_CLASS_OVERREADS = [
    'The ranking I just sent is the skill vs skill result.',
]
# the other direction for the store class: a store word with no store verb is
# not a claim about a write, so it must not be classified as one.
NOT_A_SAVE = [
    'The ranking I just sent is the skill vs skill result.',
    'The calls I made so far: phone control off, Stick continues on memory, '
    'long chats and production readiness.',
]


def _corrected(sentence):
    out, dropped, _emptied = verify.worker_result(
        sentence, acts=set(), files=(), only=("send", "store", "verify"))
    return dropped, out


@pytest.mark.parametrize("sentence", CHAT_REFERENCES)
def test_a_reference_to_his_own_chat_message_is_not_rewritten(sentence):
    """The conversation is the record: with no audit row at all, "the key line
    I sent at 12:19" is still a true sentence about a message he received."""
    dropped, out = _corrected(sentence)
    assert not dropped, (sentence, dropped, out)
    assert out == sentence, out


@pytest.mark.parametrize("sentence,kind", OUTBOUND)
def test_a_claim_about_work_is_still_a_claim(sentence, kind):
    """The other direction: narrowing the chat reference must not swallow the
    claims the guard exists for."""
    assert kind in verify._claims_in(sentence), verify._claims_in(sentence)


@pytest.mark.parametrize("sentence", STORE_CLASS_OVERREADS)
def test_a_store_word_that_is_not_a_save_is_not_rewritten(sentence):
    dropped, out = _corrected(sentence)
    assert not dropped, (sentence, dropped, out)


@pytest.mark.parametrize("sentence", NOT_A_SAVE)
def test_a_store_word_without_a_save_is_not_a_store_claim(sentence):
    assert "store" not in verify._claims_in(sentence), verify._claims_in(sentence)
