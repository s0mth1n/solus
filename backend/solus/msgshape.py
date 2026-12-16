"""One answer, every door: how a long reply is split, and what a channel
that cannot show markdown gets instead.

The rule the transports share (12-16): a long answer is split where it still
reads - between paragraphs, then between lines, then between list items,
then between sentences, then between words - and never inside a URL, inside
a code fence, or between a list marker and its item. The parts keep their
order and nothing is dropped. A fenced block that is itself longer than the
limit is split at line boundaries and every part keeps a fence around it, so
no part is ever left dangling open.

Channels differ only in how they carry formatting: Telegram renders markdown
to HTML, WhatsApp has its own small markup (*bold*, _italic_, ```mono```), and
a channel with none of it gets plain words. None of them ever gets raw
"**" or "##".
"""

from __future__ import annotations

import re

# a URL is atomic: splitting inside one turns a link into two dead strings
URL_RE = re.compile(r"https?://[^\s<>\[\]\"']+")
# a fence line is ``` or ```lang and nothing else: a line that merely
# starts with ``` (a closing fence with words after it, a mangled answer)
# is ordinary text, because treating it as an opener would swallow the rest
FENCE_RE = re.compile(r"^\s*```([A-Za-z0-9_+.#-]*)\s*$")
ITEM_RE = re.compile(r"^\s*(?:[-*+•]|\d{1,3}[.)])\s+")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def is_fence(line: str) -> bool:
    return bool(FENCE_RE.match(line))


def _units(lines: list[str]) -> list[dict]:
    """Group lines into units that must not be split by the packer: a whole
    fenced block, one list item with its continuation lines, a blank-line
    separated paragraph, or a single line."""
    out: list[dict] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if is_fence(line):
            close = next((j for j in range(i + 1, n) if is_fence(lines[j])),
                         None)
            if close is None:
                # an opener with no closing fence is not a code block: it is
                # a line, and everything after it belongs to the answer
                out.append({"kind": "text", "lines": [line]})
                i += 1
                continue
            lang = FENCE_RE.match(line).group(1).strip()
            out.append({"kind": "fence", "lang": lang,
                        "lines": lines[i + 1:close]})
            i = close + 1
            continue
        if not line.strip():
            out.append({"kind": "blank", "lines": [line]})
            i += 1
            continue
        item = [line]
        i += 1
        if ITEM_RE.match(line):
            # a list item owns its wrapped lines: a bullet is never left
            # alone at the end of one message with its words in the next
            while i < n and lines[i].strip() and not ITEM_RE.match(lines[i]) \
                    and not is_fence(lines[i]):
                item.append(lines[i])
                i += 1
        out.append({"kind": "text", "lines": item})
    return out


def _render(unit: dict) -> str:
    if unit["kind"] == "fence":
        return "```" + unit["lang"] + "\n" + "\n".join(unit["lines"]) + "\n```"
    return "\n".join(unit["lines"])


def _split_sentences(text: str) -> list[str]:
    return [p for p in SENTENCE_RE.split(text) if p]


def _split_words(text: str, limit: int) -> list[str]:
    """Last resort before a hard cut: words, with a URL kept whole. A word
    that alone is longer than the limit (a monster URL) is cut only there,
    because there is nowhere else to cut it."""
    out, cur = [], ""
    for word in text.split(" "):
        if cur and len(cur) + 1 + len(word) > limit:
            out.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}" if cur else word
        while len(cur) > limit:
            out.append(cur[:limit])
            cur = cur[limit:]
    if cur:
        out.append(cur)
    return out


def _split_long(text: str, limit: int) -> list[str]:
    """One unit longer than the limit: sentences, then words."""
    parts, cur = [], ""
    for sentence in _split_sentences(text):
        if len(sentence) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.extend(_split_words(sentence, limit))
            continue
        if cur and len(cur) + 1 + len(sentence) > limit:
            parts.append(cur)
            cur = sentence
        else:
            cur = f"{cur} {sentence}" if cur else sentence
    if cur:
        parts.append(cur)
    return parts


def _split_fence(unit: dict, limit: int) -> list[str]:
    """A fenced block longer than the limit: cut at line boundaries and
    give every part its own opening and closing fence."""
    lang = unit["lang"]
    reserve = len("```" + lang) + len("\n```") + 2
    parts, cur = [], []
    size = 0
    for line in unit["lines"]:
        if cur and size + 1 + len(line) > limit - reserve:
            parts.append(cur)
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur or not parts:
        parts.append(cur)
    return ["```" + lang + "\n" + "\n".join(p) + "\n```" for p in parts]


def split(text: str, limit: int = 4000) -> list[str]:
    """The parts of one answer for one channel, in order, each at most
    `limit` characters unless a single atomic thing (one fence line, one
    URL) is itself longer."""
    text = str(text or "")
    if not text.strip():
        return []
    if len(text) <= limit:
        return [text]
    out: list[str] = []
    cur = ""
    for unit in _units(text.split("\n")):
        rendered = _render(unit)
        if unit["kind"] == "blank":
            if cur:
                cur += "\n"
            continue
        if len(rendered) > limit:
            if cur.strip():
                out.append(cur.rstrip("\n"))
                cur = ""
            if unit["kind"] == "fence":
                out.extend(_split_fence(unit, limit))
            else:
                out.extend(_split_long(rendered, limit))
            continue
        joined = f"{cur}\n{rendered}" if cur else rendered
        if len(joined) > limit:
            if cur.strip():
                out.append(cur.rstrip("\n"))
            cur = rendered
        else:
            cur = joined
    if cur.strip():
        out.append(cur.rstrip("\n"))
    out = [p for p in out if p.strip()]
    # the one rule nothing may break: every character of the answer is in
    # exactly one part. If any path above lost a line, the plain split is
    # used instead - it drops nothing, whatever the shape of the text.
    if _flat("".join(out)) != _flat(text):
        return _split_long(text, limit)
    return out


def _flat(text: str) -> str:
    """The content of a text with its whitespace and its fence lines
    removed: a part that reopens a fence adds markers the source does not
    have, and that is not lost content."""
    body = re.sub(r"(?m)^\s*```.*$", "", str(text or ""))
    return re.sub(r"\s+", "", body)


def for_whatsapp(text: str) -> str:
    """WhatsApp's own small markup, and nothing raw: **bold** becomes *bold*,
    __italic__ becomes _italic_, a heading loses its hashes, a markdown link
    becomes its label and URL, and a fenced block becomes ```mono```."""
    t = str(text or "")
    t = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1: \2", t)
    t = re.sub(r"\*\*(.+?)\*\*", r"*\1*", t, flags=re.S)
    t = re.sub(r"(?<![\w_])__(.+?)__(?![\w_])", r"_\1_", t, flags=re.S)
    t = re.sub(r"(?m)^#{1,6}\s+", "", t)
    return t


def for_plain(text: str) -> str:
    """A channel with no formatting at all: the words, without the markers."""
    t = str(text or "")
    t = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", t)
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t, flags=re.S)
    t = re.sub(r"(?<![\w_])__(.+?)__(?![\w_])", r"\1", t, flags=re.S)
    t = re.sub(r"`([^`\n]+)`", r"\1", t)
    t = re.sub(r"(?m)^#{1,6}\s+", "", t)
    return t
