"""One place that turns what he typed into an FTS5 query.

THE FAILURE THIS EXISTS FOR (12-19). FTS5 has its own query language: a hyphen
is NOT, OR and NOT are operators, `*` is a prefix wildcard, a quote starts a
phrase, `:` names a column. He does not know that. He asks "what did I say
about 41-17-22" and the matcher reads it as 41 AND NOT 17 AND NOT 22 and
returns nothing - a confident empty answer, indistinguishable from a fact never
stored. That is the worst answer a memory tool can give.

Measured on a real store: recall("41-17-22") returned 0 rows while the fact was
in the table, and recall("41 17 22") also returned 0, because the tokenizer
dropped every word of two characters or fewer. A safe combination, a door code
or a set number is exactly the kind of thing he stores and asks for.

THE RULES, in one place so every query follows them:
  - what he typed is TEXT. Every term is quoted, so a hyphen, OR, NOT, AND,
    NEAR, a quote, an asterisk, a colon, a parenthesis or a caret inside it is
    a character in a word and never syntax.
  - short tokens survive when they are numbers: "41" is a code, not noise.
    Non-numeric tokens of one or two characters are dropped because they are
    punctuation and pronouns ("a", "of", "is").
  - the caller decides which words are filler; this module does not carry a
    stopword list, so the vocabulary stays where the meaning is.

Anything that builds a MATCH from text a person wrote goes through here.
"""
import re

#: FTS5 reserves these when they are bare words in a query
_RESERVED = {"OR", "AND", "NOT", "NEAR"}

_WORD = re.compile(r"\w+", re.UNICODE)


def terms(text: str, *, most: int = 0) -> list:
    """The words worth searching for, in the order he said them.

    Short numeric tokens are kept (a code is a code); short non-numeric ones
    are dropped. A reserved word he typed is kept as text - it is quoted later,
    so it cannot act as an operator.
    """
    out = []
    for w in _WORD.findall(text or ""):
        if len(w) < 2 and not w.isdigit():
            continue
        out.append(w)
    if most:
        out = out[:most]
    return out


def quote(term: str) -> str:
    """One term, as an FTS5 phrase: quoted, with any quote of its own doubled."""
    return '"' + str(term).replace('"', '""') + '"'


def join(words) -> str:
    """Already-chosen words as an OR query. Empty in, empty out."""
    kept = [w for w in (words or []) if str(w).strip()]
    return " OR ".join(quote(w) for w in kept)


def query(text: str, *, most: int = 8, mode: str = "or") -> str:
    """What he typed, as an FTS5 query. Empty string when there is nothing.

    An empty result means "do not search", which the caller must treat as its
    own case - a search for nothing is not an answer of none.
    """
    words = terms(text, most=most)
    if not words:
        return ""
    if mode == "and":
        return " AND ".join(quote(w) for w in words)
    return " OR ".join(quote(w) for w in words)


def is_reserved(word: str) -> bool:
    return str(word).upper() in _RESERVED
