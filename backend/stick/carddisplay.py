"""Approval-prompt display: make hidden content in a command visible.

PORT of Hermes' agent/redact_approval_display.py (f5d5b38, MIT), verbatim.

Why it exists, in their words and ours: the card is the only place the owner
consents. A card that renders something other than the bytes that run makes his
yes a yes to a different command. Code points that render as nothing, or as a
line break, or that reorder what follows them, become visible escapes: every
control, format, private-use, unassigned and surrogate code point, line and
paragraph separators, and blank-rendering marks and letters in other categories.
Ordinary non-ASCII text is untouched. Padding that pushes the tail off screen
collapses to a marker while real indentation is kept, because a card he cannot
parse is its own failure.

Display only: the executed command, the assessment and the action keys never
see this copy.
"""

from __future__ import annotations

import re
import unicodedata

# Approval-prompt display integrity: the copy a human approves must show everything that will run.
# Code points that render as nothing or as a line break become visible escapes: every control,
# format, private-use, unassigned and surrogate code point (category C*, except tab/newline), line
# and paragraph separators (Zl/Zp), and blank-rendering marks/letters in other categories (variation
# selectors incl. U+E0100-E01EF, CGJ, Khmer/Mongolian selectors, Hangul fillers, Braille blank).
# Ordinary non-ASCII text is untouched. Padding that pushes the tail off screen or past a preview
# cut (space runs, whitespace-only lines) collapses to a marker; real indentation is kept.
_APPROVAL_NON_ASCII_RE = re.compile(r"[^\x20-\x7e\t\n]+")
_APPROVAL_BLANK_GLYPHS = frozenset(
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0"
    + "".join(map(chr, range(0xFE00, 0xFE10))) + "".join(map(chr, range(0xE0100, 0xE01F0))))
_APPROVAL_SPACE = r"[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]"
# Mid-line runs (after visible text) of 21+, or line-leading runs past any sane indentation.
_APPROVAL_PAD_RE = re.compile(rf"(?<=\S){_APPROVAL_SPACE}{{21,}}|(?m:^){_APPROVAL_SPACE}{{65,}}")
# 3+ consecutive blank or whitespace-only lines; the match ends at a newline so the next line keeps its indent.
_APPROVAL_BLANK_RE = re.compile(rf"\n(?:{_APPROVAL_SPACE}*\n){{3,}}")
_APPROVAL_SAME_CHAR_RUN_RE = re.compile(r"(.)\1*", re.DOTALL)
# Prose mode (questions shown to a human, never executed) surfaces only what can hide or reorder
# text: controls, bidi embeddings/overrides/isolates, line/paragraph separators and padding. ZWJ,
# ZWNJ and variation selectors stay, because emoji and scripts such as Persian need them.
_PROSE_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _escape_approval_run(run: str, prose: bool = False) -> str:
    """Escape the invisible code points of a non-ASCII run; 4+ repeats of one show once with their count."""
    def one(m: re.Match) -> str:
        ch, n = m.group(1), len(m.group())
        cat = unicodedata.category(ch)
        if prose:
            hidden = cat == "Cc" or cat in ("Zl", "Zp") or ch in _PROSE_BIDI_CONTROLS
        else:
            hidden = ch in _APPROVAL_BLANK_GLYPHS or cat[0] == "C" or cat in ("Zl", "Zp")
        if not hidden:
            return m.group()
        esc = ch.encode("unicode_escape").decode("ascii")
        return f"⟨{esc} ×{n}⟩" if n >= 4 else esc * n
    return _APPROVAL_SAME_CHAR_RUN_RE.sub(one, run)


def sanitize_command_for_display(text: str | None, *, prose: bool = False) -> str:
    """Make hidden content in an approval-prompt string visible; clean text comes back unchanged.

    Display-only: the executed command, smart assessment and allowlist keys never see this copy.
    ``prose=True`` is the lighter pass for question text (see ``_PROSE_BIDI_CONTROLS``)."""
    if not text:
        return ""
    out = _APPROVAL_NON_ASCII_RE.sub(lambda m: _escape_approval_run(m.group(), prose), text)
    out = _APPROVAL_BLANK_RE.sub(lambda m: f"\n⟨+{m.group().count(chr(10)) - 1} blank lines⟩\n", out)
    return _APPROVAL_PAD_RE.sub(lambda m: f" ⟨+{len(m.group())} whitespace chars⟩ ", out)

def escape_bidi(text: str | None) -> str:
    """Escape only the bidirectional embeddings, overrides and isolates.

    The output path is not the card. The card is about to run something, so
    every code point matters and the full pass applies. Output has already
    run: the risk is misreading, not misexecution, and the text may be copied,
    so an escaped ZWJ or variation selector would no longer be the literal
    thing that came back. A bidi control has no legitimate presence in shell
    output and can reverse the order of everything after it, so it is the one
    class escaped here."""
    if not text:
        return ""
    return "".join(
        ch.encode("unicode_escape").decode("ascii") if ch in _PROSE_BIDI_CONTROLS else ch
        for ch in text)

# A PATH IN A SENTENCE IS DISPLAY TEXT (main 12-16).
#
# THE CLASS LIST IS PYLINT'S, NOT OURS: pylint-dev/pylint,
# pylint/checkers/unicode.py, at c98853a5e62870641906636e5de7ea58a3727c02
# (2026-11-18). They implement PEP 672 for source code, and the two lists below
# are copied from it with their reasons kept:
#
#   BIDI_UNICODE  the embeddings, overrides and isolates, plus RIGHT-TO-LEFT
#                 MARK. They deliberately leave out LEFT-TO-RIGHT MARK (U+200E)
#                 because it is the default direction for latin text and cannot
#                 be used to hide anything - that exclusion is theirs and it is
#                 the kind of judgement a copied list buys.
#   BAD_CHARS     backspace, carriage return, SUB, ESC, NUL and ZERO WIDTH
#                 SPACE: the characters that overwrite or hide text in a
#                 terminal, each with the escape they use.
#
# WHAT WE ADD, and why each one is not covered by theirs: LINE SEPARATOR
# (U+2028) and PARAGRAPH SEPARATOR (U+2029), which end a line in a sentence
# rather than hiding text inside it; and the BYTE ORDER MARK (U+FEFF), which
# travels invisibly in copied text. Everything else that is Cc is added for the
# same reason the bell is: a path in a sentence carries no control character at
# all, and an escaped one is still readable.
_PYLINT_BIDI = (
    "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
    "\u200f",
)
_PYLINT_BAD = ("\b", "\r", "\x1a", "\x1b", "\x00", "\u200b")
_OURS = ("\u2028", "\u2029", "\ufeff")
# THE CF RULE, MINUS THE TWO JOINERS THAT ARE LEGITIMATE IN A NAME.
#
# DECIDED AS A PERSON READING A PATH, NOT AS A CHARACTER CLASS (main 12-16):
# SOFT HYPHEN (U+00AD), WORD JOINER (U+2060) and LEFT-TO-RIGHT MARK (U+200E) are
# all escaped here, and pylint's exclusion of LRM does not carry over. None of
# them can REORDER a path the way U+202E can, which is their argument - but a
# path is a value, not a sentence, and an invisible character inside it makes
# two different files look identical on screen. /etc/a<LRM>b and /etc/ab are
# different paths that read the same, and the reader has to be able to tell them
# apart. That is the same problem this class exists to stop, one step quieter.
#
# The prose and reply path keeps LRM for the opposite reason: there it is part
# of the text, and RTL scripts use it. See _BIDI_KEPT_IN_PROSE.
#
# Cf is
# invisible by definition and most of it has no business in a path - SOFT
# HYPHEN and WORD JOINER hide text exactly as the bidi controls do, and pylint's
# list does not name them because it checks source code. The joiners are the
# exception the Devanagari argument actually justifies: ZWNJ and ZWJ change how
# a word renders in Persian, Devanagari and Indic scripts, so a path with one
# is a real path and escaping it would mangle the name.
_CF_JOINERS = ("\u200c", "\u200d")


def _unsafe_set() -> frozenset:
    out = set(_PYLINT_BIDI) | set(_PYLINT_BAD) | set(_OURS)
    out |= {chr(c) for c in range(0x20) if chr(c) not in "\t\n"}
    out |= {chr(c) for c in range(0x7f, 0xa0)}
    # the whole Cf class, less the two joiners a real filename may carry
    out |= {chr(c) for c in range(0x110000)
            if unicodedata.category(chr(c)) == "Cf"}
    return frozenset(out - set(_CF_JOINERS))


_UNSAFE_IN_A_SENTENCE = _unsafe_set()


def escape_unsafe(text: str | None) -> str:
    """Escape the code points listed in _UNSAFE_IN_A_SENTENCE; other text is
    returned unchanged, so an ordinary path reads as itself."""
    if not text:
        return ""
    return "".join(
        ch.encode("unicode_escape").decode("ascii")
        if ch in _UNSAFE_IN_A_SENTENCE else ch
        for ch in text)
