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
# a heading line: one to six hashes, a space, and something after it
HEADING_RE = re.compile(r"^#{1,6}[ \t]+\S")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def utf16(s: str) -> int:
    """The length a platform's cap actually counts: UTF-16 code units.

    Telegram's 4096 is code units, so an astral character (an emoji, a CJK
    extension B glyph) costs two of them while Python's len() counts one. A
    reply of 2,500 emoji is 2,500 to len() and 5,000 to Telegram, which
    rejects it as too long - so measuring in code points splits a message the
    platform will refuse and leaves the parts under a cap that is not the cap.

    Ported from NousResearch/hermes-agent, gateway/platforms/base.py:222
    (`utf16_len`), which records the same discrepancy found in Rust's
    chars().count() (nearai/ironclaw#2304).
    """
    return len(s.encode("utf-16-le")) // 2


def _m(s: str) -> int:
    """How much of a channel's budget a piece of text costs."""
    return utf16(s)


def _cut_to(s: str, budget: int) -> int:
    """The longest prefix of s that costs at most `budget` units.

    Codepoints are not units: slicing 4,000 codepoints of emoji gives 8,000
    units, so a hard cut has to walk characters rather than indices. Never
    returns 0 for a non-empty string, so a caller cannot loop for ever on a
    character that alone is wider than the budget.
    """
    if _m(s) <= budget:
        return len(s)
    used, i = 0, 0
    for ch in s:
        cost = 2 if ord(ch) > 0xFFFF else 1
        if used + cost > budget:
            break
        used += cost
        i += 1
    return max(1, i)


def is_fence(line: str) -> bool:
    return bool(FENCE_RE.match(line))


def map_outside_fences(text: str, fn, code_fn=None) -> str:
    """Apply `fn` to the parts of a text that are not code.

    A fence is code, not markup: `**kwargs`, `__init__`, a `#` comment at
    column zero and a `**` glob are all things a person wrote on purpose,
    and a rewrite that runs over them hands him code that will not run
    (12-16: `def __init__(self, **kwargs)` reached storage as
    `def __init__(self, kwargs)` and `2**8` as `28`).

    One implementation for the whole tree: `telegram._outside_code` owns the
    rule, including a span in backticks, and this is the name msgshape's
    callers use. Imported at call time so the two modules never import each
    other at module level."""
    from .telegram import _outside_code
    return _outside_code(text, fn, code_fn=code_fn)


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
    return _bind_headings(out)


def _bind_headings(units: list[dict]) -> list[dict]:
    """A heading and the text under it are one unit (12-17).

    The packer closes a part when the next unit does not fit, so a heading
    that fitted at the end of one part ended up alone at the bottom of a
    message with its own text at the top of the next: read on a phone that is
    a fragment, and the answer looks broken in the middle for no reason.
    Bound here, the two can never be separated, and when the pair is itself
    too long _split_long cuts it at a sentence, so the heading still travels
    with the first sentence it introduces.

    Only a text unit is absorbed. A fenced block keeps its own unit, because
    a cut inside a fence has to reopen the fence and this path would not.
    """
    bound: list[dict] = []
    i = 0
    while i < len(units):
        unit = units[i]
        if (unit["kind"] == "text" and len(unit["lines"]) == 1
                and HEADING_RE.match(unit["lines"][0].strip())):
            j, blanks = i + 1, []
            while j < len(units) and units[j]["kind"] == "blank":
                blanks = units[j]["lines"]
                j += 1
            if j < len(units) and units[j]["kind"] == "text":
                bound.append({"kind": "text",
                              "lines": unit["lines"] + blanks
                              + units[j]["lines"]})
                i = j + 1
                continue
        bound.append(unit)
        i += 1
    return bound


def _render(unit: dict) -> str:
    if unit["kind"] == "fence":
        return "```" + unit["lang"] + "\n" + "\n".join(unit["lines"]) + "\n```"
    return "\n".join(unit["lines"])


def _split_sentences(text: str) -> list[str]:
    return [p for p in SENTENCE_RE.split(text) if p]


def _close(parts: list[str], cur: str, sep: str, limit: int) -> str:
    """Close `cur` at a cut and return what the next part must start with.

    THE SEPARATOR GOES TO ONE SIDE, AND FITS ON THAT SIDE (#338 follow-up).
    The join that built `cur` implied `sep` between it and whatever comes
    next; a close that dropped it lost a character per boundary. But a part
    already at the limit cannot take it, and a part longer than the limit is
    a send that fails - worse than the typo it fixes. So when it does not
    fit, the same character starts the next part instead: nothing is lost,
    nothing is doubled, and no part is over the limit.
    """
    if cur and _m(cur) + _m(sep) <= limit:
        parts.append(cur + sep)
        return ""
    parts.append(cur)
    return sep


def _cut_over(parts: list[str], cur: str, limit: int) -> str:
    """Hand back `cur` with anything over the limit already in `parts`.

    The one place a part is cut back under the limit (#362 review): a
    separator that could not fit on the part it belonged to, a single word
    longer than the whole limit, a code line longer than the room its fence
    leaves. Three copies of this loop is how the fourth bug gets written.
    """
    while _m(cur) > limit:
        at = _cut_to(cur, limit)
        parts.append(cur[:at])
        cur = cur[at:]
    return cur


def _take(parts: list[str], cur: str, sep: str, nxt: str,
          limit: int) -> str:
    """Start the next part with `nxt`, carrying `sep` if it would not fit.

    _close puts the separator on the part that ends at the cut when it fits
    there. When it does not, the same character starts the next part - and
    that part has to be cut back under the limit too, or the rule fixes a
    lost space by sending a part the channel refuses (#338 follow-up).
    """
    return _cut_over(parts, _close(parts, cur, sep, limit) + nxt, limit)


def _split_words(text: str, limit: int) -> list[str]:
    """Last resort before a hard cut: words, with a URL kept whole. A word
    that alone is longer than the limit (a monster URL) is cut only there,
    because there is nowhere else to cut it."""
    out, cur = [], ""
    for word in text.split(" "):
        if URL_RE.fullmatch(word) and _m(word) > limit:
            # a link is atomic even past the limit: cutting it leaves two
            # dead strings and no way to reach the page (12-16)
            if cur:
                out.append(cur)
                cur = ""
            out.append(word)
            continue
        if cur and _m(cur) + 1 + _m(word) > limit:
            cur = _take(out, cur, " ", word, limit)
        else:
            cur = f"{cur} {word}" if cur else word
            # a single word longer than the limit has nowhere to break: the
            # same cut-back as every other place, not a fourth copy of it
            cur = _cut_over(out, cur, limit)
    if cur:
        out.append(cur)
    return out


def _split_long(text: str, limit: int) -> list[str]:
    """One unit longer than the limit: sentences, then words."""
    parts, cur = [], ""
    for sentence in _split_sentences(text):
        if _m(sentence) > limit:
            prefix = _close(parts, cur, " ", limit) if cur else ""
            cur = ""
            words = _split_words(sentence, limit)
            if prefix and words:
                extra: list[str] = []
                head = _cut_over(extra, prefix + words[0], limit)
                words[0:1] = extra + [head]
            parts.extend(words)
            continue
        if cur and _m(cur) + 1 + _m(sentence) > limit:
            # a sentence can be exactly at the limit, so the separator the
            # close hands back cannot always ride on it: _take cuts the
            # result back under the limit instead of sending a part the
            # channel refuses
            cur = _take(parts, cur, " ", sentence, limit)
        else:
            cur = f"{cur} {sentence}" if cur else sentence
    if cur:
        parts.append(cur)
    return parts


def _split_fence(unit: dict, limit: int) -> list[str]:
    """A fenced block longer than the limit: cut at line boundaries and
    give every part its own opening and closing fence.

    EVERY CANDIDATE PART IS RENDERED AND MEASURED (#362). The old code
    computed a `reserve` and subtracted it, and both halves were wrong: the
    markers were counted off by hand and the check was skipped for the first
    line of a part, so a 3,990-character line inside a ```python fence came
    out as a 4,004-character part and a 5,000-character one as 5,014 - over
    WhatsApp's body cap, which does not re-split what it is handed. Counting
    the markers correctly would be right today and wrong the moment anyone
    changes how a fence is emitted, so what is measured is the string that
    will actually be sent.
    """
    lang = unit["lang"]

    def render(lines: list[str]) -> str:
        return "```" + lang + "\n" + "\n".join(lines) + "\n```"

    parts: list[list[str]] = []
    cur: list[str] = []
    for line in unit["lines"]:
        while True:
            if cur and _m(render(cur + [line])) > limit:
                parts.append(cur)
                cur = []
                continue
            if not cur and _m(render([line])) > limit:
                # a line with no break in it, longer than the part it has to
                # live in: cut it as late as the rendered part still fits,
                # and keep the rest for the next part
                best, lo, hi = 1, 1, len(line)
                while lo <= hi:
                    mid = (lo + hi) // 2
                    if _m(render([line[:mid]])) <= limit:
                        best, lo = mid, mid + 1
                    else:
                        hi = mid - 1
                parts.append([line[:best]])
                line = line[best:]
                continue
            cur.append(line)
            break
    if cur or not parts:
        parts.append(cur)
    return [render(p) for p in parts]


def split(text: str, limit: int = 4000) -> list[str]:
    """The parts of one answer for one channel, in order, each at most
    `limit` characters unless a single atomic thing (one fence line, one
    URL) is itself longer."""
    text = str(text or "")
    if not text.strip():
        return []
    if _m(text) <= limit:
        return [text]
    out: list[str] = []
    cur = ""
    for unit in _units(text.split("\n")):
        rendered = _render(unit)
        if unit["kind"] == "blank":
            if cur:
                # A BLANK RUN IS PART OF THE PART IT FOLLOWS, and it counts
                # against the limit (#338 follow-up): every blank line used
                # to ride on a part already at the limit, so the closing
                # separator plus the run pushed it past the channel's cap and
                # the send failed.
                if _m(cur) + 1 > limit:
                    out.append(cur)
                    cur = "\n"
                else:
                    cur += "\n"
            continue
        if _m(rendered) > limit:
            if cur.strip():
                out.append(cur.rstrip("\n"))
                cur = ""
            if unit["kind"] == "fence":
                out.extend(_split_fence(unit, limit))
            else:
                out.extend(_split_long(rendered, limit))
            continue
        joined = f"{cur}\n{rendered}" if cur else rendered
        if _m(joined) > limit:
            if cur.strip():
                # the newline the join implied goes to the part that ends
                # here when it fits there, else it starts the next one: the
                # same rule as the spaces above (#338 follow-up)
                cur = _take(out, cur, "\n", rendered, limit)
            else:
                cur = rendered
        else:
            cur = joined
    if cur.strip():
        out.append(cur)
    out = [p for p in out if p.strip()]
    # the one rule nothing may break: every character of the answer is in
    # exactly one part. If any path above lost a line, the plain split is
    # used instead - it drops nothing, whatever the shape of the text.
    if _flat("\n".join(out)) != _flat(text):
        return carry_marks(_split_long(text, limit))
    # the carry runs last, after the check above: closing and reopening a
    # marker is the one change that is meant to alter the parts
    return carry_marks(out)


#: the delimiters our renderer knows, widest first
MARK_UNITS = ("**", "__", "*", "_")


def _prose_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of the stretches that are not code: fenced blocks and
    inline spans in backticks are code, and a marker inside them is text."""
    spans: list[tuple[int, int]] = []
    pos = 0
    lines = text.split("\n")
    offset = 0
    fence = None
    for line in lines:
        start, offset = offset, offset + len(line) + 1
        if fence is None and is_fence(line):
            fence = line.strip()
            continue
        if fence is not None:
            if is_fence(line):
                fence = None
            continue
        # inline spans on this line: a run of backticks closed by the same
        # width later on the same line
        i = 0
        piece = 0
        while i < len(line):
            if line[i] != "`":
                i += 1
                continue
            run = i
            while run < len(line) and line[run] == "`":
                run += 1
            width = run - i
            close = line.find("`" * width, run)
            while close >= 0 and line[close:close + width + 1] == "`" * (width + 1):
                close = line.find("`" * width, close + width + 1)
            if close < 0:
                i = run
                continue
            spans.append((start + piece, start + i))
            piece = close + width
            i = close + width
        spans.append((start + piece, start + len(line)))
    _ = pos
    return [(a, b) for a, b in spans if b > a]


def open_marks(text: str) -> list[str]:
    """The markdown delimiters still open at the end of *text*, outermost first.

    Ported from Hermes' telegram_chunking (open_mdv2_entities / _raw_emphasis_
    tokens), narrowed to the delimiters our renderer knows. A marker closes
    the innermost entity of its kind, else opens one; an opener must be
    followed by a non-space and a closer preceded by one, so a " * " bullet or
    "5 * 3" is arithmetic and never an entity; "_" additionally needs a
    non-word neighbour, so snake_case is a name. Escaped markers are text."""
    stack: list[str] = []
    for start, end in _prose_spans(text):
        prose = text[start:end]
        i = 0
        while i < len(prose):
            if prose[i] == "\\":
                i += 2
                continue
            unit = next((m for m in MARK_UNITS if prose.startswith(m, i)),
                        None)
            if unit is None:
                i += 1
                continue
            before = prose[i - 1] if i else ""
            after = prose[i + len(unit):i + len(unit) + 1]
            if unit[0] == "_":
                can_open = bool(after) and not after.isspace() and (
                    not before or not (before.isalnum() or before == "_"))
                can_close = bool(before) and not before.isspace() and (
                    not after or not (after.isalnum() or after == "_"))
            else:
                can_open = bool(after) and not after.isspace()
                can_close = bool(before) and not before.isspace()
            if stack and stack[-1] == unit and can_close:
                stack.pop()
            elif can_open:
                stack.append(unit)
            i += len(unit)
    return stack


def carry_marks(parts: list[str]) -> list[str]:
    """Close each part's open delimiters and reopen them in the next part.

    A split runs on the source markdown, so a cut inside **bold** leaves one
    unbalanced marker in each half and the renderer escapes both: he reads
    literal asterisks on either side of the boundary. Hermes carries the
    entities across its MarkdownV2 chunks the same way (telegram_chunking._carry);
    that version is MarkdownV2-specific, so only the carry is ported. The
    closers go where the prose ends, never inside a fence."""
    out: list[str] = []
    reopen = ""
    for index, part in enumerate(parts):
        body = reopen + part
        reopen = ""
        if index < len(parts) - 1:
            marks = open_marks(body)
            if marks:
                spans = _prose_spans(body)
                at = spans[-1][1] if spans else len(body)
                # A CLOSER AFTER WHITESPACE CLOSES NOTHING (#338 follow-up):
                # a part now ends with the separator its cut implied, and
                # "**viktig **" is not bold - the marker has to go before the
                # trailing space, not after it.
                while at > 0 and body[at - 1].isspace():
                    at -= 1
                body = body[:at] + "".join(reversed(marks)) + body[at:]
                reopen = "".join(marks)
        out.append(body)
    return out


def _flat(text: str) -> str:
    """The content of a text, for the "nothing was lost" check.

    IT IS NOT A COMPLETENESS CHECK (#338 follow-up). Prose is compared with
    its whitespace dropped, on purpose: a part that reflows words - the same
    words on different lines - is not counted as a change, and a part that
    reopens a fence adds markers the source does not have. The cost is that a
    separator lost at a cut is invisible here, which is how a space went
    missing at every boundary while this guard stayed quiet. The character
    property is pinned by tests/test_the_parts_are_the_message.py; this
    function only asks whether the words survived.
    A fence is compared line by line: code joined onto one line has lost
    its shape with every character still there, and the old whitespace-blind
    comparison could not see it (12-16)."""
    lines = str(text or "").split("\n")
    toks: list[str] = []
    prose: list[str] = []
    i, n = 0, len(lines)

    def flush() -> None:
        if prose:
            toks.append("".join(prose))
            prose.clear()

    while i < n:
        if not is_fence(lines[i]):
            prose.append(re.sub(r"\s+", "", lines[i]))
            i += 1
            continue
        close = next((j for j in range(i + 1, n) if is_fence(lines[j])), n)
        flush()
        # A CUT INSIDE A CODE LINE ADDS A NEWLINE THE SOURCE DOES NOT HAVE
        # (#362). Every part of a long fence carries its own markers, so the
        # parts joined back together are several fence blocks where the
        # source had one, and a line cut in two becomes two lines. Comparing
        # the code with its newlines removed keeps what this check is for -
        # a character lost or gained - without failing a split that is
        # correct and sending it down the unfenced fallback instead.
        #
        # WHAT THIS GIVES UP: the reflow check no longer runs on code. It was
        # about the prose path (12-16, code joined onto one line); fences are
        # their own units there, so nothing on the prose path can reflow a
        # fence, and the shape of code is pinned by
        # tests/test_a_fence_part_fits_its_limit.py instead. A boundary
        # marker the guard could see would have kept the old check and given
        # the guard one more thing to understand, which is one more thing to
        # get wrong.
        # NO rstrip (#362): a fence body can end in a space - a cut lands
        # right after one whenever the next character does not fit - and
        # stripping it made the comparison one character short, which sent
        # the correct split to the fallback. Only the newlines a part
        # boundary introduces are ignored, and nothing else.
        toks.append(re.sub(r"\n", "", "\n".join(lines[i + 1:close])))
        i = close + 1
    flush()
    # JOINED WITH NOTHING, NOT WITH A NEWLINE (#362): a part boundary is not
    # a character. Every part of a long fence carries its own markers, so the
    # parts joined back together are several fence blocks where the source
    # had one - a newline between tokens here is a difference the split
    # introduced, and it sent a correct split down the unfenced fallback.
    return "".join(t for t in toks if t)


def for_whatsapp(text: str) -> str:
    """WhatsApp's own small markup, and nothing raw: **bold** becomes *bold*,
    __italic__ becomes _italic_, a heading loses its hashes, and a markdown
    link becomes its label and URL. A fenced block is left exactly as
    written: WhatsApp shows ```mono``` already, and its *bold* / _italic_
    rules would eat the underscores in `__init__` and the asterisks in
    `**kwargs` (12-16)."""

    def inline(t: str) -> str:
        t = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1: \2", t)
        t = re.sub(r"\*\*(.+?)\*\*", r"*\1*", t, flags=re.S)
        t = re.sub(r"(?<![\w_])__(.+?)__(?![\w_])", r"_\1_", t, flags=re.S)
        return re.sub(r"(?m)^#{1,6}[ \t]+", "", t)

    return map_outside_fences(str(text or ""), inline)


def for_plain(text: str) -> str:
    """A channel with no formatting at all: the words, without the markers.
    A fenced block keeps its markers and its characters: `__init__` is a
    name and a `#` is a comment, not emphasis to be stripped."""

    def inline(t: str) -> str:
        t = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", t)
        t = re.sub(r"\*\*(.+?)\*\*", r"\1", t, flags=re.S)
        t = re.sub(r"(?<![\w_])__(.+?)__(?![\w_])", r"\1", t, flags=re.S)
        return re.sub(r"(?m)^#{1,6}[ \t]+", "", t)

    return map_outside_fences(str(text or ""), inline,
                              code_fn=lambda s: s[1:-1])
