"""The rules this repo writes down about itself, checked against its code.

A general review knows what is usually wrong. A repo also has its own rules,
written in a CONVENTIONS.md, an AGENTS.md, a CONTRIBUTING.md or an
.editorconfig, and a finding is worth more when it names the rule it breaks
and where that rule is written.

The rule list is not in this file. It is read from the repo's own documents,
so adding a rule to the document adds a check. The shapes that can be turned
into a check without guessing are:

  - Never `token`                     no line may contain token
  - Never `token` without `other`     a line with token must also contain other
  - Must not `token`                  same as Never
  - Always `token` after `other`      a line with token must contain other

Anything else in those documents is reported as a rule it could not read,
with the reason, and is not enforced: a rule it half understands is a
finding he cannot trust.
"""
from __future__ import annotations

import os
import re

RULE_FILES = ("CONVENTIONS.md", "AGENTS.md", "CONTRIBUTING.md",
              "docs/CONVENTIONS.md", ".editorconfig", "STYLE.md")
MAX_RULES = 60

# the bold markers are allowed: a derived file writes "**Never** `token`"
_NEG = re.compile(r"^\s*[-*]\s*\**\s*(?:never|must not|must never|do not|"
                  r"don't)\b\**\s*(.+)$", re.I)
_POS = re.compile(r"^\s*[-*]\s*\**\s*(?:always|prefer)\b\**\s*(.+)$",
                  re.I)
_TICK = re.compile(r"`([^`]+)`")


def _docs(root: str) -> list:
    out = []
    for name in RULE_FILES:
        p = os.path.join(root, name)
        if os.path.isfile(p):
            out.append(p)
    return out


def rules(root: str) -> dict:
    """{"checks": [...], "skipped": [(text, where, why)], "docs": [...]}"""
    found = {"checks": [], "skipped": [], "docs": _docs(root)}
    for doc in found["docs"]:
        try:
            with open(doc, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            m = _NEG.match(line)
            negative = bool(m)
            m = m or _POS.match(line)
            if not m:
                continue
            where = "%s:%d" % (os.path.relpath(doc, root), i)
            text = m.group(1).strip()
            check = _to_check(text, where, negative)
            if check:
                found["checks"].append(check)
            else:
                found["skipped"].append(
                    (text, where, "no code token I can test without guessing"))
            if len(found["checks"]) >= MAX_RULES:
                break
    return found


def _to_check(text: str, where: str, negative: bool = False) -> dict:
    """Turn one written rule into one check, or None if it is ambiguous."""
    ticks = _TICK.findall(text)
    if not ticks:
        return None
    token = ticks[0]
    low = text.lower()
    if " without " in low and len(ticks) >= 2:
        return {"rule": text, "where": where, "token": token,
                "needs": ticks[1],
                "cost": "this line uses %s without %s, which this repo's own "
                        "rules require" % (token, ticks[1])}
    if re.search(r"\b(after|with|unless|in)\b", low) and len(ticks) >= 2:
        # "timeout= in a subprocess.run(" anchors on the SECOND token: the
        # rule is about calls, and the first token is what they must carry
        token, need = (ticks[1], ticks[0]) if re.search(r"\bin\b", low) \
            else (ticks[0], ticks[1])
        return {"rule": text, "where": where, "token": token,
                "needs": need,
                "cost": "this line uses %s, and this repo's rules say it goes "
                        "with %s" % (token, need)}
    if negative and " without " not in low and " after " not in low:
        return {"rule": text, "where": where, "token": token, "needs": "",
                "cost": "this repo's own rules say never %s" % token}
    return None


def check(root: str, files: list | None = None) -> dict:
    """Run the repo's written rules over its code."""
    got = rules(root)
    out = {"checks": got["checks"], "skipped": got["skipped"],
           "docs": [os.path.relpath(d, root) for d in got["docs"]],
           "findings": [], "text": ""}
    if not got["checks"]:
        out["text"] = _render(out, 0)
        return out
    paths = files or _py_files(root)
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            for c in got["checks"]:
                if c["token"] not in line:
                    continue
                if c["needs"] and c["needs"] in "\n".join(
                        lines[i - 1:i + 2]):
                    continue          # the requirement may be on the next line
                out["findings"].append({
                    "class": "convention", "path": path, "line": i,
                    "severity": "medium", "rule": c["rule"],
                    "where": c["where"], "cost": c["cost"]})
    out["text"] = _render(out, len(paths))
    return out


def _py_files(root: str) -> list:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") and d not in
                       ("__pycache__", "node_modules", "out", "venv",
                        ".venv")]
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                out.append(os.path.join(dirpath, fn))
            if len(out) >= 400:
                return out
    return out


def merge(review_findings: list, conv_findings: list) -> list:
    """Both together, without saying the same thing twice on one line."""
    taken = {(os.path.abspath(f["path"]), f["line"]) for f in review_findings}
    out = list(review_findings)
    for f in conv_findings:
        if (os.path.abspath(f["path"]), f["line"]) in taken:
            continue
        out.append(f)
        taken.add((os.path.abspath(f["path"]), f["line"]))
    return out


def _render(res: dict, n_files: int) -> str:
    if not res["docs"]:
        return ("This repo does not write its rules down in a CONVENTIONS.md, "
                "AGENTS.md, CONTRIBUTING.md, STYLE.md or .editorconfig, so "
                "there is nothing of its own to check. I have not invented "
                "rules for it.")
    lines = ["Read %d rule%s from %s."
             % (len(res["checks"]), "" if len(res["checks"]) == 1 else "s",
                ", ".join(res["docs"]))]
    if res["skipped"]:
        lines.append("")
        lines.append("Rules I could not read, so I did not enforce them:")
        for text, where, why in res["skipped"][:6]:
            lines.append("  %s (%s) - %s" % (text[:70], where, why))
    finds = res["findings"]
    if not finds:
        lines.append("")
        lines.append("The code follows every rule I could read. Nothing to "
                     "report.")
        return "\n".join(lines)
    by_rule = {}
    for f in finds:
        by_rule.setdefault((f["rule"], f["where"]), []).append(f)
    lines.append("")
    lines.append("%d place%s break%s %d of this repo's own rules:"
                 % (len(finds), "" if len(finds) == 1 else "s",
                    "s" if len(finds) == 1 else "",
                    len(by_rule)))
    for (rule, where), hits in sorted(by_rule.items(),
                                      key=lambda kv: -len(kv[1])):
        lines.append("")
        lines.append('  "%s" (%s) - %d place%s'
                     % (rule[:90], where, len(hits),
                        "" if len(hits) == 1 else "s"))
        for f in hits[:3]:
            lines.append("    %s:%d"
                         % (os.path.relpath(f["path"], os.path.dirname(
                             os.path.dirname(f["path"])) or "."), f["line"]))
        if len(hits) > 3:
            lines.append("    ... and %d more" % (len(hits) - 3))
    return "\n".join(lines)
