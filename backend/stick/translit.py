"""Devanagari to Latin, borrowed rather than written.

Whisper returns Hinglish in Devanagari when the speaker has an Indian accent
(docs/ASR-ACCENT.md), and the whole pipeline behind the turn - the people
record, the date words, the tool arguments - is written for Latin. Teaching
every parser a second script is a much bigger surface than converting once, on
the way in.

The mapping is `indic-transliteration` (MIT), the maintained Sanskrit/Hindi
transliterator: it does the script work, this module does the two things it
does not - strip the diacritics a Latin pipeline cannot use, and leave text
that is already Latin exactly as it was. The original Devanagari is never
thrown away: the caller keeps it for the line it shows him.
"""
from __future__ import annotations

import re

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")

# Is the library the mapping comes from actually installed? Asked once, at
# import, because the alternative is the failure this module had on its first
# clean install: to_latin silently hands back Devanagari, every test that
# checks the Latin form fails, and the runtime never says a word about why.
try:                       # pragma: no cover - the happy path is the import
    from indic_transliteration import sanscript as _sanscript  # noqa: F401
    AVAILABLE = True
    MISSING = ""
except Exception as _e:    # noqa: BLE001 - any import failure means no map
    AVAILABLE = False
    MISSING = f"{type(_e).__name__}: {_e}"[:160]

# diacritics a Latin pipeline cannot carry, and what they become
_FOLD = str.maketrans({
    "ā": "a", "ī": "i", "ū": "u", "ṛ": "ri", "ṝ": "ri", "ḷ": "l",
    "ē": "e", "ō": "o", "ṃ": "n", "ṁ": "n", "ḥ": "h", "ñ": "n",
    "ṅ": "n", "ṭ": "t", "ḍ": "d", "ṇ": "n", "ś": "sh", "ṣ": "sh",
    "Ā": "A", "Ī": "I", "Ū": "U", "Ṃ": "N", "Ś": "Sh", "Ṣ": "Sh",
})


_VOWELS = set("aeiouAEIOU")


def _schwa_delete(text: str) -> str:
    """Drop the final 'a' Hindi does not pronounce.

    IAST writes the inherent vowel, so "kal" comes out "kala" and "dopahar"
    comes out "dopahara" - and the date words the parser looks for are gone.
    Schwa deletion is a documented rule, not a word list: a word-final 'a'
    after a consonant is not pronounced. Words of one or two letters are left
    alone, and so is anything ending in another vowel."""
    out = []
    for word in str(text or "").split():
        core, tail = word, ""
        while core and not core[-1].isalpha():
            tail = core[-1] + tail
            core = core[:-1]
        if len(core) > 2 and core[-1] == "a" and core[-2] not in _VOWELS:
            core = core[:-1]
        out.append(core + tail)
    return " ".join(out)


def has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI.search(str(text or "")))


def to_latin(text: str) -> str:
    """The Latin form of a transcript, or the text unchanged when it already
    is Latin. Never raises: a transliterator that fails must not cost him the
    turn, so the original comes back and the caller can say so."""
    text = str(text or "")
    if not has_devanagari(text):
        return text
    try:
        from indic_transliteration import sanscript
        from indic_transliteration.sanscript import transliterate
        latin = transliterate(text, sanscript.DEVANAGARI, sanscript.IAST)
    except Exception:
        return text
    latin = latin.translate(_FOLD)
    latin = _schwa_delete(latin)
    # their output keeps Devanagari punctuation and stray marks
    latin = latin.replace("।", ".").replace("ऽ", "'")
    latin = re.sub(r"[\u0900-\u097F]", "", latin)
    return re.sub(r"\s+", " ", latin).strip()


def both_forms(text: str) -> tuple[str, str]:
    """(what the turn reads, what he is shown). The shown form keeps the
    Devanagari when there was any, and the Latin beside it, so a name that
    transliterated oddly is visible rather than silent."""
    original = str(text or "").strip()
    latin = to_latin(original)
    if latin == original:
        return original, original
    return latin, f"{original} ({latin})"
