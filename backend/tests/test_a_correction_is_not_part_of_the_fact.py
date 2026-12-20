"""A correction's instruction is not part of the fact (#51, 12-19).

THE DEFECT, measured on main 72e472dc. `store.strip_imperative` is the one door
every fact writer passes (store._remember calls it, and the remember tool's own
strip runs before it), and its cue pattern covered the remember family only:

    strip_imperative("update that: mom's flight is now 9pm")  -> unchanged
    strip_imperative("actually, mom's flight is now 9pm")     -> unchanged
    strip_imperative("correction: mom's flight is now 9pm")   -> unchanged
    strip_imperative("remember that mom's flight is now 9pm") -> "mom's flight is now 9pm"

So a fact saved from a correction kept the instruction on the front of it, and
every later recall showed him the instruction rather than the fact. The row is
right about the value and wrong about what it says it is: "update that: mom's
flight is now 9pm" is a sentence about a request, not a fact about a flight.

THE FIX. The correction cues join the same strip, in the same door, with the
same guard: a single letter after the cue is a label and keeps its cue
("note a is filed" is a note called a), and a cue that would leave nothing is
not a cue. Only the forms that are instructions are matched - "update that",
"update this", "update it", "update the fact", "correction", "correct that",
"actually" - so a sentence that merely starts with the same word ("update the
plumber is coming monday") is left alone.
"""
from solus.store import Store, strip_imperative


def test_the_correction_cue_is_not_the_fact():
    """The sentence from the issue, and the two other shapes of it."""
    assert strip_imperative("update that: mom's flight is now 9pm") == \
        "mom's flight is now 9pm"
    assert strip_imperative("actually, mom's flight is now 9pm") == \
        "mom's flight is now 9pm"
    assert strip_imperative("correction: mom's flight is now 9pm") == \
        "mom's flight is now 9pm"


def test_a_fact_saved_from_a_correction_reads_back_as_the_fact(tmp_path):
    """The whole path, not the helper: saved through the store, read back by
    the store's own recall."""
    st = Store(str(tmp_path))
    try:
        rid = st.remember("fact", "update that: mom's flight is now 9pm",
                          status="confirmed", source="tool", trust="owner")
        assert rid, "the fact was not stored at all"
        assert st.memory_get(rid)["text"] == "mom's flight is now 9pm"
        said = [str(r) for r in st.recall("mom flight")]
        assert any("mom's flight is now 9pm" in r for r in said), said
        assert not any("update that" in r for r in said), said
    finally:
        st.close()


def test_a_remember_cue_still_strips():
    """The behaviour that already worked, held so the new cues cannot take
    its place."""
    assert strip_imperative("remember that mom's flight is now 9pm") == \
        "mom's flight is now 9pm"


def test_a_label_after_the_cue_keeps_its_cue():
    """A single letter after a cue is a name, not a sentence: stripping would
    store "a is filed" with the subject gone."""
    assert strip_imperative("note a is filed") == "note a is filed"


def test_a_sentence_that_only_starts_with_the_same_word_is_untouched():
    """"update" is only an instruction in the forms that name what to
    update; a sentence that begins with the same word is a fact as it
    stands."""
    for t in ("update the plumber is coming monday",
              "keep the receipt in the drawer",
              "the correction is in the margin"):
        assert strip_imperative(t) == t
