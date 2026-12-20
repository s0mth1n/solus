"""The reserved control-token family a provider may print instead of calling.

ONE RECOGNISER, THREE CALLERS (solus #362). A model served through an
OpenAI-compatible endpoint normally puts a tool call in the structured
`tool_calls` field. Some checkpoints, some providers' chat templates and some
quantised builds print the call into the message text in the template's own
reserved tokens instead, and then the completion has no `tool_calls` at all:

    <|tool_call|>calendar_list<|tool_call|><|tool_call_arg|>start_date
    <|tool_call_arg|>2026-12-22<|tool_call_arg|><|tool_call_arg|>end_date
    <|tool_call_arg|>2026-12-22<|tool_call_arg|><|tool_call_close|>

Before this module, `llm.py` had `_LEAK_MARK = r"<\\s*(?:tool_call|[^<>]*invoke
\\s+name=)"`, which cannot match `<|tool_call|>`: after `<` it wants
whitespace-or-nothing and the token has a pipe there. So the guard did not
fail on that shape, it never ran - the markup was stored as the assistant's
message and delivered to the owner, and the tool it named never ran.

WHY A FAMILY AND NOT A LIST OF DELIMITERS. The three tokens below are one
envelope: a name, repeated key/value pairs, and a close. Three separate exact
checks would each need their own stray-token handling and their own streaming
prefix rule, and the next token in the same family (`tool_call_end`, a
provider's `tool_call_result`) would be a fourth. One bounded alternation over
the family, used by the parser, the streaming hold and the threat scan, is the
whole recogniser.

BOUNDED ON PURPOSE. `<|tool_call_arg|>` is 17 characters; the widest token is
26. Nothing here is a general angle-bracket scanner, so ordinary prose
(`price < 5 and > 3`), HTML, and a code fence full of generics are not touched:
`strip` removes only a matched envelope and `has` is a plain search for these
three exact tokens. A message that merely talks ABOUT the token (a docstring
in the reply, the text of this file quoted in a chat) is not a call and is not
treated as one - and recognition is not authorization: nothing here executes
anything. What the caller does with `names` is its decision, and for the reply
path the decision is to discard the completion and retry through the
structured-call interface (see `Agent._chat_inner`), never to run a call read
out of text.
"""

from __future__ import annotations

import re

#: The family, longest name first so the alternation cannot stop at
#: `tool_call` when the token is `tool_call_arg`.
FAMILY = (r"<\|\s{0,4}(?:tool_call_arg|tool_call_close|tool_call)"
          r"\s{0,4}\|>")

#: Every reserved token of the family, anywhere in the text.
MARK = re.compile(FAMILY, re.I)

#: The two tokens that carry structure, for the parser below.
_ARG = re.compile(r"<\|\s{0,4}tool_call_arg\s{0,4}\|>", re.I)
_CLOSE = re.compile(r"<\|\s{0,4}tool_call_close\s{0,4}\|>", re.I)

#: The literal forms the streaming hold compares a buffer suffix against.
#: Kept in step with FAMILY by hand - there are three of them and they are
#: written out here because a prefix test needs the characters, not a pattern.
TOKENS = ("<|tool_call|>", "<|tool_call_arg|>", "<|tool_call_close|>")

#: The family WITH STRUCTURE: a token, then an argument or close token within
#: 2000 characters. A bare `<|tool_call|>` followed by a word is prose about
#: the token - a quotation, a docstring, a message asking what it means - and
#: is not a call. Bounded so threatscan's chunking can prove it safe.
#:
#: ACROSS LINES, THE SAME WAY THE REPLY PATH READS IT (12-21 review). The
#: filler here was `[^\n]{0,2000}?` while `_envelopes` walked from a token to
#: the next one wherever it was, so a provider that put each token on its own
#: line - which is what the recorded wire shape looks like once a client
#: wraps it - was a call to the reply path and half a call to the scan. The
#: reviewer's split probe came out flagged only because two of its argument
#: tokens happened to share a line. One shape, one reading: the filler crosses
#: lines here too, so anything this pattern calls a call is one the reply path
#: also cuts, and nothing the scan reports can be prose the parser keeps.
ENVELOPE = (FAMILY + r"[\s\S]{0,2000}?"
            r"<\|\s{0,4}(?:tool_call_arg|tool_call_close)\s{0,4}\|>")

#: How many envelopes one completion may carry before the rest is treated as
#: an unparseable tail. A model that loops the token is not calling eight
#: tools; it is stuck, and a bound keeps the parse linear on a hostile body.
MAX_CALLS = 8

#: The most of one envelope body that is read at all.
MAX_BODY = 4000


def has(text: str) -> bool:
    """Whether the text carries a token of the family."""
    return bool(text) and MARK.search(text) is not None


def hold(buf: str) -> tuple[str, str, bool]:
    """Split a streaming buffer into (safe to show, keep back, token seen).

    A stream that is going to be filtered at the end is already too late: the
    app has drawn the characters. So the buffer is split here instead. The
    safe part is everything that cannot still become a token; the kept part is
    the longest suffix that is a proper prefix of one (`<`, `<|`, `<|tool_ca`
    and so on), which is exactly the text a later chunk could complete. When a
    token is found the caller gets `True` and must stop showing the completion:
    the text after it is the payload, not prose.
    """
    text = buf or ""
    if not text:
        return "", "", False
    m = MARK.search(text)
    if m is not None:
        # the region from the token on is held, not dropped: whether it is a
        # call or a quotation is decided by `structured`, and a quotation has
        # to reach the screen eventually.
        return text[:m.start()], text[m.start():], True
    keep = 0
    for tok in TOKENS:
        for k in range(min(len(tok) - 1, len(text)), 0, -1):
            if text.endswith(tok[:k]):
                keep = max(keep, k)
                break
    if not keep:
        return text, "", False
    return text[:len(text) - keep], text[len(text) - keep:], False


def _one_call(body: str) -> tuple[str, dict]:
    """(name, args) out of one envelope body, or ("", {}) when it names none.

    The recorded shape puts the name first, then the pairs. Empty segments are
    dropped before pairing because a provider that emits the arg token twice
    between two pairs would otherwise shift every key onto a value.
    """
    segs = [s.strip() for s in _ARG.split(body[:MAX_BODY])]
    segs = [s for s in segs if s]
    if not segs:
        return "", {}
    name = MARK.sub("", segs[0]).strip().split()[0:1]
    if not name:
        return "", {}
    name = name[0]
    if not re.fullmatch(r"[A-Za-z_][\w.:-]{0,63}", name):
        return "", {}
    args: dict = {}
    rest = segs[1:]
    for i in range(0, len(rest) - 1, 2):
        k = rest[i]
        if re.fullmatch(r"[\w.:-]{1,64}", k):
            args[k] = rest[i + 1]
    return name, args


def _envelopes(text: str):
    """(start, end, body, structured) for each envelope region, in order.

    STRUCTURE IS THE WHOLE TEST (solus #376). A token on its own names no
    call: `<|tool_call|>` followed by the word "is" is a sentence about the
    token. A call carries an argument or a close token, and only that is
    treated as one - so a quotation is neither cut nor dispatched, and a
    benign message that quotes this module's own docstring is not reported as
    a forged tool call.
    """
    s = str(text or "")
    i = 0
    n = 0
    while n < MAX_CALLS:
        m = MARK.search(s, i)
        if m is None:
            return
        rest = s[m.end():]
        c = _CLOSE.search(rest)
        end = m.end() + (c.end() if c else len(rest))
        body = rest[:c.start()] if c else rest
        region = s[m.start():end]
        structured = bool(_ARG.search(region)) or bool(_CLOSE.search(region))
        n += 1
        i = end
        yield m.start(), end, body, structured


def structured(text: str) -> bool:
    """Whether the text carries an envelope that is shaped like a call."""
    return any(env[3] for env in _envelopes(text))


def calls(text: str) -> list:
    """The calls the text's envelopes name, as [{"name", "arguments"}]."""
    out: list = []
    for _start, _end, body, is_call in _envelopes(text):
        if not is_call:
            continue
        name, args = _one_call(body)
        if name:
            out.append({"name": name, "arguments": args})
    return out


def strip(text: str) -> tuple[str, list]:
    """(text without the envelopes, the tool names they named).

    The surrounding prose is kept exactly as it was: the envelope is cut out
    where it stands and nothing else is rewritten. A completion that was only
    the envelope comes back as "" - the caller decides what to do about that,
    and for a reply it is the honest failure line, never an empty answer.
    """
    s = str(text or "")
    if not has(s):
        return text, []
    out: list[str] = []
    names: list[str] = []
    i = 0
    for start, end, body, is_call in _envelopes(s):
        if not is_call:
            continue                      # a quotation stays where it is
        out.append(s[i:start])
        i = end
        name, _args = _one_call(body)
        if name:
            names.append(name)
    out.append(s[i:])
    clean = "".join(out)
    if clean == s:
        return text, []
    return clean.strip(), names
