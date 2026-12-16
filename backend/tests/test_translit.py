"""Devanagari in, Latin out: the turn gets words its parsers can use, and he
still sees what was actually said."""
import pytest

from solus import translit

# the real transcript of the Indian-English fixture (docs/ASR-ACCENT.md)
HEARD = ("कल दोपहर तीन बजे प्रिया को पूने के ओफिस में मिलना है, "
         "इनवॉइस ले आना.")


def test_the_time_the_name_and_the_object_survive_transliteration():
    latin = translit.to_latin(HEARD)
    assert not translit.has_devanagari(latin)
    assert "priy" in latin.lower()          # the name
    assert "baje" in latin.lower()          # the time word
    assert "inava" in latin.lower() or "inva" in latin.lower()   # invoice
    assert "pUne".lower() in latin.lower() or "pune" in latin.lower()


def test_latin_text_is_left_exactly_as_it_was():
    for text in ("remind me to call Suresh tomorrow at 7:40 pm", "", None):
        assert translit.to_latin(text) == (text or "")


def test_he_is_shown_the_devanagari_and_the_latin_beside_it():
    turn_text, shown = translit.both_forms(HEARD)
    assert "priy" in turn_text.lower()
    assert HEARD.strip()[:12] in shown       # what was said, still there
    assert turn_text in shown                # and the Latin beside it
    assert translit.both_forms("plain english") == ("plain english",
                                                    "plain english")


def test_a_missing_library_returns_the_original_rather_than_failing(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_lib(name, *a, **k):
        if name.startswith("indic_transliteration"):
            raise ImportError("not installed")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_lib)
    assert translit.to_latin(HEARD) == HEARD     # the turn still has words
