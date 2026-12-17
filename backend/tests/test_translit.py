"""Devanagari in, Latin out: the turn gets words its parsers can use, and he
still sees what was actually said.

THESE NEED indic_transliteration, and a machine without it reports five reds
that are not defects: to_latin returns its input unchanged, so every
assertion about Latin words fails while the product is fine. A missing
optional dependency is stated here as a skip with its reason, so an
environment red cannot hide a real one - the reason is what a reader sees in
the summary, and the module still degrades honestly without it.
"""
import pytest

from solus import translit

pytest.importorskip(
    "indic_transliteration.sanscript",
    reason="transliteration needs the indic_transliteration package; "
           "without it to_latin returns the Devanagari unchanged and these "
           "tests measure the environment, not the product")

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


# the date words the parser actually looks for, in Devanagari
DATE_WORDS = {"कल": "kal", "दोपहर": "dopahar", "बजे": "baje",
              "सुबह": "subah"}


def test_the_date_words_the_parser_looks_for_survive():
    """Schwa deletion is what turns "kala dopahara" back into the words the
    date parser knows."""
    for deva, want in DATE_WORDS.items():
        assert translit.to_latin(deva) == want, deva
    latin = translit.to_latin(HEARD)
    # the ones this sentence actually contains: kal, dopahar and baje
    for want in ("kal", "dopahar", "baje"):
        assert want in latin.split(), (want, latin)


def test_the_romanisation_it_cannot_reach_yet_is_named():
    """Not every Hinglish spelling comes out: these are the ones the parser
    will still miss, kept as a test so the gap is visible rather than
    discovered in production."""
    assert translit.to_latin("आज") == "aj"        # parser wants "aaj"
    assert translit.to_latin("शाम") == "sham"     # parser wants "shaam"
    assert translit.to_latin("पांच") == "panc"    # parser wants "paanch"
    assert translit.to_latin("तीन") == "tin"      # parser wants "teen"


def test_the_transliteration_library_is_installed_and_declared():
    """The mapping is a library, not something written here, so the library
    has to be in requirements.txt and it has to be on the box.

    Without this test the failure is silent: to_latin hands back the
    Devanagari unchanged, every Latin assertion elsewhere fails for a reason
    that looks like a logic bug, and the runtime keeps working in the wrong
    script. It cost a gate run to find that (main, 2026-12-16)."""
    import os

    from solus import translit
    assert translit.AVAILABLE, (
        f"indic-transliteration is not importable: {translit.MISSING}")
    req = os.path.join(os.path.dirname(__file__), "..", "requirements.txt")
    text = open(req, encoding="utf-8").read()
    declared = [ln for ln in text.splitlines()
                if ln.split("#")[0].strip().lower().startswith(
                    "indic-transliteration")]
    assert declared, "indic-transliteration is not declared in requirements.txt"
