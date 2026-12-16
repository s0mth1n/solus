"""Scrub internal ids from anything the owner can read."""

from __future__ import annotations

import re

_PAREN_ID = re.compile(r"[ \t]*[(\[]\s*(?:(?:task|job|watch|reminder)\s*)?#\d+\s*[)\]]",
                       re.I)
_TASK_ID = re.compile(r"\b[Tt]ask\s+#\d+\b")
_WATCH_ID = re.compile(r"\b[Ww]atch\s+#\d+\b")
_BARE_ID = re.compile(r"(?<![\w&/])#\d+\b[ \t]*")

_DATA_DIR = ""

# Set once at boot: does this box own a row with that id? The scrub runs in
# the funnel, in the transport and on summaries, and all three have to answer
# the same question the same way - threading a predicate through every call
# site is how they drift apart.
_OWNED = None


def set_owner(fn) -> None:
    """Install the ownership check (see scrub_ids)."""
    global _OWNED
    _OWNED = fn


def set_data_dir(path: str) -> None:
    """The host path owner-visible text must never carry (D916): replies
    are chat answers, and /home/sandbox/... or /tmp/... in them reads as
    a machine, not an assistant."""
    global _DATA_DIR
    _DATA_DIR = (path or "").rstrip("/")


def scrub_ids(text: str, owned=None) -> str:
    """'task #34' and '(#34)' never reach the owner, and a bare '#34' goes
    only when this box owns that number.

    `owned(n)` answers whether the number is a row id this box owns. A bare
    '#n' the box cannot attribute is LEFT ALONE, and that is deliberate: an
    outgoing filter fails CLOSED when what it hides is secret and fails OPEN
    when what it hides is cosmetic. A row number is cosmetic, and the cost of
    a wrong deletion is a reference number vanishing from a sentence that still
    reads as if it were complete - "Ref #4471-A" becomes "Ref -A", "Page 12 of
    #100" becomes "Page 12 of." - which he cannot act on and would not notice.
    A bare '#12' in a reply is a small oddity by comparison. When `owned` is
    None or raises, the text goes through unchanged."""
    if text and _DATA_DIR and _DATA_DIR in text:
        text = text.replace(_DATA_DIR + "/", "").replace(_DATA_DIR, "")
    if text and "no network" in text:
        # the shell sandbox's internal tag: the model quotes it verbatim
        text = re.sub(r"\s*[\(\[]no network[\)\]]", "", text)
    if not text or "#" not in text:
        return text

    check = owned if owned is not None else _OWNED

    def internal(number: int) -> bool:
        """True only when this box says it owns that id."""
        if check is None:
            return False
        try:
            return bool(check(number))
        except Exception:      # noqa: BLE001 - cannot answer: let it through
            return False

    def digits(match) -> int:
        return int(re.sub(r"\D", "", match.group(0)) or 0)

    before = text
    text = _PAREN_ID.sub(lambda m: "" if internal(digits(m)) else m.group(0),
                         text)
    # these two replace rather than delete, and they read correctly
    text = _TASK_ID.sub("your task", text)
    text = _WATCH_ID.sub("your watch", text)
    text = _BARE_ID.sub(lambda m: "" if internal(digits(m)) else m.group(0),
                        text)
    if text == before:
        return text            # nothing removed: the tidying below is for
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)   # what a removal leaves
    # a scrubbed line can end up double-spaced
    text = re.sub(r"(?<=\S) {2,}(?=\S)", " ", text)
    return re.sub(r"[ \t]+$", "", text, flags=re.M)


import re as _re_ph

_PLACEHOLDER = _re_ph.compile(
    r"\s*(?:[\(\[]\s*(?:empty|no\s+(?:reply|response|output))\s*[\)\]]"
    r"|\(\s*(?:empty|no|silent)\s+(?:reply|response|output)\b[^)\n]*\))",
    _re_ph.I)


def strip_placeholders(text: str) -> str:
    """Drop "(empty)", "[empty]" and "(no reply)" markers wherever they sit,
    whatever the case. They are a model's stand-in for nothing, never words
    for the owner."""
    if not isinstance(text, str):
        return text
    return _PLACEHOLDER.sub("", text).strip() if _PLACEHOLDER.search(text) \
        else text
