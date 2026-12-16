"""No hint may contain a word of the audio it is about to transcribe.

The vocabulary hint measured at 87% did so by listing the sentence's own words
- paanch, baje, shaam, kal, bhej dena, phone karna hai - which is the answer
handed to the transcriber. With a vocabulary that shares no word with the
truth the same hint gives 47%, and the honest number is the one that matters.

So the rule is a test, not a habit: the candidate vocabulary and the hint in
use are both checked against every fixture's truth, and a helper is checked
against arbitrary text so a runtime hint can be screened the same way.
"""
import json
import os
import re

from solus import asr

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "voice")
RECORDED = json.load(open(os.path.join(FIX, "recorded.json"), encoding="utf-8"))


def tokens(text: str) -> set:
    return set(re.sub(r"[^\w\s]", " ", str(text).lower()).split())


def truths() -> dict:
    return {k: v["said"] for k, v in RECORDED.items()
            if isinstance(v, dict) and v.get("said")}


def leaks(hint: str, text: str) -> list:
    """The hint's words that also occur in the text, in order."""
    h = tokens(hint)
    return sorted(h & tokens(text))


def test_the_candidate_vocabulary_shares_no_word_with_any_fixture_truth():
    vocab = asr.hinglish_vocab()
    assert vocab, "the vocabulary file is empty or missing"
    for name, said in truths().items():
        overlap = leaks(" ".join(vocab), said)
        assert not overlap, f"{name}: the hint repeats {overlap}"


def test_the_hint_in_use_shares_no_word_with_any_fixture_truth():
    for name, said in truths().items():
        overlap = leaks(asr.PROMPT_HINGLISH, said)
        assert not overlap, f"{name}: the hint in use repeats {overlap}"


def test_the_guard_catches_a_leaking_hint():
    """The guard has to fail on the hint that actually leaked, or it is
    decoration."""
    leaking = "Common words: paanch, baje, shaam, kal, bhej dena"
    assert set(leaks(leaking, truths()["hinglish-call"])) == {"paanch", "baje", "shaam", "kal", "bhej", "dena"}
        ["baje", "bhej", "kal", "paanch", "shaam"]
    assert leaks(asr.hinglish_vocab_text(), truths()["hinglish-call"]) == []


def test_the_candidate_hint_is_built_from_the_file():
    hint = asr.candidate_hint()
    for word in asr.hinglish_vocab():
        assert word in hint, word
    assert "Keep names, times and numbers exactly as said" in hint
