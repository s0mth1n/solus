"""One direct test per mechanism, because the outcome tests cannot see it die.

A mutation sample the gate ran destroyed `_fact_key` (every fact keyed to the
empty string) and `test_two_notes_with_letter_labels_stay_two_facts` still
passed: the write-side dedupe does not treat an empty key as a match, so the
mechanism was dead and the row still stood. `strip_imperative` returning its
input unchanged survived the same test for the other reason - with nothing
stripped both notes keep their labels and stay two facts, right outcome,
wrong reason.

Everything in this file calls the mechanism itself. These are the only tests
in the suite that fail when it dies, and that is the whole point of them.
"""
from solus import agent, store


def test_the_key_of_two_notes_that_differ_by_a_label_is_two_keys():
    a = store._fact_key("note a is filed")
    b = store._fact_key("note b is filed")
    assert a and b, (a, b)
    assert a != b, "one label word did not reach the key: %r" % a


def test_the_key_of_a_real_fact_is_not_empty():
    # the exact mutation: return "" and every fact keys to the same thing,
    # which the dedupe treats as "not a match". Twelve other tests in the
    # suite do go red on that mutation; these are the ones that say the key
    # itself is what moved
    for text in ("the shoot is on friday",
                 "remember my delhi flight is on friday",
                 "note a is filed"):
        assert store._fact_key(text), text


def test_the_key_of_one_fact_worded_two_ways_is_one_key():
    assert store._fact_key("the shoot is on friday") == \
        store._fact_key("shoot is on friday")


def test_a_real_cue_is_stripped_from_the_front():
    assert store.strip_imperative(
        "remember my delhi flight is on friday") == \
        "my delhi flight is on friday"


def test_a_letter_label_is_not_stripped_as_a_cue():
    # "note a is filed" is a note called a; the cue stays
    assert store.strip_imperative("note a is filed") == "note a is filed"


def test_the_agent_path_uses_the_store_strip():
    # the wrapper the day path calls, not the retired copy beside it.
    # A plain cue is the wrong input: the two implementations agree on
    # "remember the plumber comes monday", so it proves nothing about which
    # one is wired. They part on a letter label, where the retired copy
    # strips the cue and stores "a is filed".
    assert agent._strip_imperative("note a is filed") == "note a is filed"
    assert agent._strip_imperative("remember the plumber comes monday") == \
        "the plumber comes monday"
