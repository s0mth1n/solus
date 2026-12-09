"""Scrub internal ids from anything the owner can read."""

from __future__ import annotations

import re

_PAREN_ID = re.compile(r"[ \t]*[(\[]\s*(?:(?:task|job|watch|reminder)\s*)?#\d+\s*[)\]]",
                       re.I)
_TASK_ID = re.compile(r"\b[Tt]ask\s+#\d+\b")
_WATCH_ID = re.compile(r"\b[Ww]atch\s+#\d+\b")
_BARE_ID = re.compile(r"(?<![\w&/])#\d+\b[ \t]*")


def scrub_ids(text: str) -> str:
    """'#34', 'task #34' and '(#34)' never reach the owner."""
    if text and "no network" in text:
        # the shell sandbox's internal tag: the model quotes it verbatim
        text = re.sub(r"\s*[\(\[]no network[\)\]]", "", text)
    if not text or "#" not in text:
        return text
    text = _PAREN_ID.sub("", text)
    text = _TASK_ID.sub("your task", text)
    text = _WATCH_ID.sub("your watch", text)
    text = _BARE_ID.sub("", text)
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)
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
