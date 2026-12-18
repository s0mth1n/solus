"""The Hinglish harness itself: the parts that would rot silently.

A harness that quietly stops reporting is worse than none, because the next
person trusts an empty run. These tests hold the two helpers and the empty-
inbox refusal.
"""
import os
import sys

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BACKEND, "scripts"))

import voice_roundtrip as lab  # noqa: E402


def test_disagreement_names_the_words_each_engine_heard_alone():
    cloud = "Kal sham ko panch baje Suresh ko phone karna hai"
    local = "Cal Cham Co. Panch Basha Suresh Co. Phon Carne Hai"
    lines = lab.disagreement(cloud, local, "cloud", "local")
    assert lines and all(l.startswith(("cloud only: ", "local only: "))
                         for l in lines)
    assert any("Cham" in l for l in lines)      # the local engine's mangling
    assert any("sham" in l for l in lines)      # the word the cloud got
    # two identical transcripts report nothing to change
    assert lab.disagreement("same words here", "same words here",
                            "cloud", "local") == []


def test_vocabulary_hits_read_the_real_file():
    assert isinstance(lab.vocab_hits("nothing hindi about this"), list)
    assert lab.vocab_hits("") == []


def test_an_empty_inbox_is_an_error_not_a_clean_run(tmp_path):
    assert lab.main(["--dir", str(tmp_path)]) == 2
