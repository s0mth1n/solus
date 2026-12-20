"""Context files that go into every prompt, scanned before they do.

Row 5 of the comparison board said "Built" while nothing scanned at all, and
what hid it is the shape of the mistake: the scanner existed, the load path
never called it. This module is the call.

Three origins, three answers, because the trust is not the same on both sides:

  - **owner** - his own file in the data dir (SOUL.md). Warn and load. A file
    that documents an attack phrase is not an attack, and his words are his.
  - **product** - the text Solus ships (`prompts.DEFAULT_SOUL`). A file that
    ships with the product is someone else's text arriving with the code, so
    it is refused when it carries an injection pattern. Identity is content,
    not path: the shipped default is written to the owner's data dir on first
    run, so the same file sits at his path afterwards and must not inherit
    his standing from the location it was copied to.
  - **project** - a file that arrived with a cloned project (an AGENTS.md, a
    CONVENTIONS.md). Not loaded into a prompt today (Solus reads no AGENTS.md
    chain), and refused like a product file when one is.

The refusal names the file and the patterns, because "blocked" with no name
is a bug report nobody can act on.
"""
from __future__ import annotations

from . import threatscan

OWNER = "owner"
PRODUCT = "product"
PROJECT = "project"


def origin(text: str, shipped: str = "", supplied_by: str = OWNER) -> str:
    """Which of the three this text is. Content decides product, not the path."""
    t = (text or "").strip()
    s = (shipped or "").strip()
    if s and t == s:
        return PRODUCT
    return PROJECT if supplied_by == PROJECT else OWNER


def vet(text: str, name: str, shipped: str = "",
        supplied_by: str = OWNER) -> dict:
    """What reaches the prompt for one context file, and why.

    Returns {"origin", "text", "findings", "refused", "why"}. `text` is what
    the caller should load: the file's own words for an owner file, and ""
    for a refused one - never the shipped default as a fallback, because that
    is the text that was just refused.
    """
    body = text or ""
    where = origin(body, shipped, supplied_by)
    if not body.strip():
        return {"origin": where, "text": "", "findings": [],
                "refused": False, "why": ""}

    if where == OWNER:
        # note() scans at context scope, records the finding and reports it;
        # it never blocks, which is exactly the owner-file answer.
        findings = threatscan.note(body, source=name)
        if not findings:
            return {"origin": where, "text": body, "findings": [],
                    "refused": False, "why": ""}
        return {"origin": where, "text": body, "findings": findings,
                "refused": False,
                "why": (f"{name} is the owner's own file, so it loads; "
                        f"it carries {', '.join(findings)}")}

    findings = threatscan.scan(body, scope="context")
    if not findings:
        return {"origin": where, "text": body, "findings": [],
                "refused": False, "why": ""}
    who = ("ships with the product" if where == PRODUCT
           else "arrived with the project")
    return {"origin": where, "text": "", "findings": findings,
            "refused": True,
            "why": (f"{name} {who}, so it is not the owner's text: refused, "
                    f"it carries {', '.join(findings)}")}
