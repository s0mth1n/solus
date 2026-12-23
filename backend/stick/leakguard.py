"""A tool call written as prose is not an answer, and must never be sent.

Ported from senara-solutions/mika, crates/mika-agent/src/agent.rs
(detect_prose_style_tool_call, PROSE_TOOL_CALL_RE, PR #680 for issue #569),
read at their head d5b9c91. Their rule, in their words: when the model ends a
turn with something like `tool_name({"key": "val"})` instead of using the
structured API, re-prompt once and do not show it.

The gate is the part that makes it usable: the identifier has to be a tool
that is actually registered, so a code example in an explanation ("call
foo({"x": 1}) to do it") is not a leak. Without the gate every code block
about JSON would be suppressed.

The XML form is mika's older guard (detect_text_based_tool_call): a reply
carrying `<function=...` or `</tool_call>` is markup that leaked, not prose.
"""
from __future__ import annotations

import re

#: `identifier( {` - a function-call shape with a JSON object argument
PROSE_TOOL_CALL_RE = re.compile(r"\b(\w+)\s*\(\s*\{")

#: markup that only exists inside a tool-call protocol
LEAKED_MARKUP = ("<function=", "</tool_call>", "<tool_call>")


def prose_tool_call(text: str, tool_names) -> str | None:
    """The tool name written as prose, or None.

    `tool_names` is the set of tools the turn offered. A name not in it is
    prose about code, not a leaked call.
    """
    text = text or ""
    if "(" not in text:
        return None
    names = tool_names if isinstance(tool_names, (set, frozenset)) \
        else set(tool_names or ())
    for m in PROSE_TOOL_CALL_RE.finditer(text):
        if m.group(1) in names:
            return m.group(1)
    return None


def leaked_markup(text: str) -> str | None:
    """The markup fragment that leaked, or None."""
    for frag in LEAKED_MARKUP:
        if frag in (text or ""):
            return frag
    return None


def looks_leaked(text: str, tool_names) -> str | None:
    """One entry point: the tool name for a prose call, the fragment for
    markup, None for an ordinary reply."""
    return prose_tool_call(text, tool_names) or leaked_markup(text)


CORRECTION = (
    "[Your reply contained a tool call written as text ({what}). Do not "
    "write tool calls as text - use the tool calling mechanism you were "
    "given. Answer the question in words, or call the tool properly.]"
)
