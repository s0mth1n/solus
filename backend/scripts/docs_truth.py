"""Docs truth: every marked claim in the docs has something behind it.

    cd backend && python3 scripts/docs_truth.py      (or ./scripts/docs-check.sh)

The docs the owner reads and judges Solus by drift: a row claims a behaviour
the code does not have, or still calls something a gap after it landed. He
has caught that himself, and each time it costs trust. So a claim that names
a behaviour carries a marker tying it to the thing that makes it true, and
this command fails when the backing is gone.

A marker is an HTML comment on the claim's line (invisible in the rendered
doc), so it sits next to the words it is about:

    <!--claim: web_research | code=solus/tools.py::web_research -->
    <!--claim: reminders | test=tests/test_cron_gate.py::test_... -->
    <!--claim: browser_off | config=browser_enabled=False -->
    <!--claim: one_command_deploy | file=deploy/install.sh -->
    <!--claim: whatsapp_not_built | unverified=absence of an adapter ... -->
    <!--claim: row_69_browser | row=69 | config=browser_enabled -->
    <!--claim: row_2 | missing=solus/agent.py::compact_midturn -->
    <!--claim: row_28 | route=a spreadsheet tool that does not exist yet -->

Kinds:
  code=<path>::<literal>   the file exists and contains that text
  test=<path>[::<name>]    the file exists and defines that test
  file=<path>              the path exists
  config=<field>=<value>   solus.config.Config has that field with that default
  row=<n>                  a COMPARISON.md feature row; with config=, a row
                           that says the feature is built while the key
                           defaults to off must say so in the row
  missing=<path>::<text>  the claim is that the thing is ABSENT: the file
                           exists and does not contain that text. It fails
                           the day the text appears, because the gap the row
                           describes has then closed
  route=<where>            the claim names where the missing thing will come
                           from. Nothing in the tree backs it, so it is
                           counted and printed as unverified, never a pass
  unverified=<reason>      the claim is not backed by anything checkable
                           today. Counted and printed, never a pass

Fails (exit 1) when: a marked claim has lost its backing, the behaviour a
test marker names is gone, a row is built-and-off without saying so, or a
marker cannot be parsed. No network, no browser, under a second.
"""
import argparse
import dataclasses
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
BACKEND = os.path.join(ROOT, "backend")
DOCS = ["README.md", "docs/COMPARISON.md", "docs/DESIGN.md",
        "docs/PROGRESS.md"]

MARKER = re.compile(r"<!--\s*claim:\s*(?P<body>.*?)-->")
# stub= and frozen= are code= with a different mutation (12-17): a body stub
# or a value freeze proves behaviour, where a rename only proves the test
# touches the symbol.
KINDS = ("code", "stub", "frozen", "test", "file", "config", "row", "missing",
         "route", "unverified")
# a row that ships off has to say so: the reader must not think it is on
OFF_PHRASE = re.compile(
    r"(?i)off by default|default off|ships off|starts off|"
    r"disabled by default|not on by default|switched off|"
    r"off unless|off until|defaults? (?:to )?off")
# a Solus cell that claims the feature is there. The table's style is to
# describe the code when the feature exists and to open with a negation when
# it does not ("None", "NOT implemented in the backend", "No document
# index"), so the test is on the opening, not on a word that a description
# of the code need never use (12-16: a row can say "browser.py, 14 tools"
# and never the word built)
NOT_BUILT = re.compile(r"(?i)^\s*(?:none|no\b|not\b|nothing|n/?a|"
                       r"\u2014|-{1,2}\s|$)")
BUILT = re.compile(r"(?i)\b(built|landed|shipped|implemented|present|"
                   r"yes)\b")


def says_built(cell: str) -> bool:
    """Whether a Solus cell claims the feature is there."""
    c = (cell or "").strip()
    if len(c) < 4 or NOT_BUILT.match(c):
        return False
    return True


class Stale(Exception):
    """The gap a marker describes has closed: good news, not a failure.

    A `missing=` marker asserts a token is absent, so it goes red the moment
    the work lands. Calling that a failure puts good news in the same bucket
    as a broken claim, and a red that means "someone shipped it" is the most
    ignorable red there is. So it gets its own status and its own message,
    and only a failed claim fails the run.
    """


class Fail(Exception):
    pass


def _config_default(field: str):
    """The default of one Config field, or raise if the field is gone."""
    if BACKEND not in sys.path:
        sys.path.insert(0, BACKEND)
    from solus.config import Config
    for f in dataclasses.fields(Config):
        if f.name == field:
            d = f.default
            if d is dataclasses.MISSING:
                raise Fail(f"config field {field} has no default")
            return d
    raise Fail(f"config field {field} does not exist")


def _resolve(path: str) -> str:
    """A doc names a path the way a reader would: from the repo root or from
    backend/ (`solus/agent.py`). Both are checked, and a path that is in
    neither is the failure."""
    if os.path.isabs(path) and os.path.exists(path):
        return path
    for base in (ROOT, BACKEND):
        full = os.path.join(base, path)
        if os.path.exists(full):
            return full
    raise Fail(f"{path} does not exist")


def _read(path: str) -> str:
    with open(_resolve(path), encoding="utf-8") as fh:
        return fh.read()


def _compare(got, want: str) -> bool:
    """Compare a config default with the marker's literal, as written."""
    if isinstance(got, bool):
        return want.strip().lower() in ("true", "false") and \
            (want.strip().lower() == "true") == got
    if isinstance(got, str):
        return want.strip().strip('"\'') == got
    try:
        return float(want) == float(got)
    except (TypeError, ValueError):
        return str(got) == want.strip()


def _row(text: str, number: str):
    """One COMPARISON.md feature row, by its number."""
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and cells[0] == number:
            return cells
    raise Fail(f"COMPARISON.md has no row {number}")


def check_claim(doc: str, name: str, body: str, texts: dict) -> dict:
    """One marker: (ok, detail). Never raises for a doc fault; returns it."""
    # a marker sits inside a markdown table row, so its own separators are
    # written \| : the pipes are escaped so the table does not grow a cell,
    # and this is the one place that puts them back
    body = body.replace("\\|", "|")
    parts = [p.strip() for p in body.split("|")]
    name = parts[0]
    kinds = {}
    for p in parts[1:]:
        if not p:
            continue
        if "=" not in p:
            raise Fail(f"marker field {p!r} is not kind=value")
        k, v = p.split("=", 1)
        k = k.strip()
        if k not in KINDS:
            raise Fail(f"unknown marker kind {k!r} (one of "
                       + ", ".join(KINDS) + ")")
        kinds[k] = v.strip()
    if not kinds:
        raise Fail("marker names nothing checkable")
    if "unverified" in kinds:
        return {"status": "unverified", "detail": kinds["unverified"][:200]}
    out = {"status": "checked", "detail": ""}
    # STUB= AND FROZEN= NAME THE SAME SHAPE AS CODE= (12-17): the difference
    # is how the prover breaks the literal - a body stub or a value freeze -
    # not what the tree must contain, so the containment and uniqueness rules
    # are the same for all three.
    _lit_kind = next((k for k in ("code", "stub", "frozen") if k in kinds), None)
    if _lit_kind:
        path, _, lit = kinds[_lit_kind].partition("::")
        if not lit:
            # code=path:: names the file itself: it has to exist
            _resolve(path)
            out["detail"] = path
            return out
        body = _read(path)
        if lit not in body:
            raise Fail(f"{path} no longer contains {lit!r}")
        # A LITERAL MUST BE UNIQUE IN ITS FILE (gate 3, 12-17): "the file
        # contains that text" was satisfied by a literal that appears seven
        # times, so a claim could be backed by a line that has nothing to do
        # with the row. The audit's prover already refuses this; the checker
        # that reads every marker did not, and it is the one that runs over
        # the whole board.
        hits = body.count(lit)
        if hits != 1:
            first = body[:body.index(lit)].count("\n") + 1
            raise Fail(f"{path} contains {lit!r} {hits} times (first at line "
                       f"{first}), so it cannot back a claim: a literal must "
                       f"appear exactly once")
        out["detail"] = f"{path} has {lit[:40]}"
    if "test" in kinds:
        path, _, fn = kinds["test"].partition("::")
        src = _read(path)
        if fn and not re.search(r"(?:async\s+)?def\s+" + re.escape(fn)
                                + r"\s*\(", src):
            raise Fail(f"the behaviour this claim names no longer exists: "
                       f"{path} has no {fn}")
        out["detail"] = f"{path}" + (f"::{fn}" if fn else "")
    if "file" in kinds:
        _resolve(kinds["file"])
        out["detail"] = kinds["file"]
    if "missing" in kinds:
        path, _, lit = kinds["missing"].partition("::")
        if not lit:
            # missing=path:: means the file itself is what is absent
            try:
                _resolve(path)
            except Fail:
                out["detail"] = f"{path} is not there"
                return out
            raise Stale(f"{path} exists now, so the gap this claim "
                        f"describes has closed: re-score the row and strike "
                        f"the marker")
        if lit in _read(path):
            raise Stale(f"{path} now contains {lit!r}, so the gap this "
                        f"claim describes has closed: re-score the row and "
                        f"strike the marker")
        out["detail"] = f"{path} has no {lit[:40]}"
    if "route" in kinds:
        # a route is checkable when the app serves it: look for the literal in
        # the app's own request table rather than trusting the claim. A route
        # that is not there stays unverified, because "not yet" and "wrong"
        # read the same from outside.
        want = kinds["route"].strip()
        if want.startswith("/"):
            for rel in ("backend/solus/appapi.py", "backend/solus/agent.py"):
                try:
                    if want in _read(rel):
                        out["detail"] = f"{want} is served"
                        return out
                except Fail:
                    continue
        return {"status": "unverified",
                "detail": "route: " + kinds["route"][:200]}
    if "config" in kinds:
        field, _, want = kinds["config"].partition("=")
        got = _config_default(field.strip())
        if want and not _compare(got, want):
            raise Fail(f"config {field.strip()} defaults to {got!r}, the "
                       f"claim says {want.strip()!r}")
        out["detail"] = f"{field.strip()}={got!r}"
    if "row" in kinds:
        if os.path.basename(doc) != "COMPARISON.md":
            raise Fail("row= is only for COMPARISON.md")
        cells = _row(texts[doc], kinds["row"])
        solus = cells[2] if len(cells) > 2 else ""
        built = says_built(solus)
        off = False
        if "config" in kinds:
            field = kinds["config"].partition("=")[0].strip()
            off = _config_default(field) is False
        if built and off and not OFF_PHRASE.search(" | ".join(cells)):
            raise Fail(f"row {kinds['row']} says the feature is built while "
                       f"{field} defaults to off, and the row does not say "
                       "so")
        out["detail"] = (f"row {kinds['row']}"
                         + (" (built, off by default, row says so)"
                            if built and off else ""))
    return out


def check(docs=None) -> list:
    """Every marker in every doc, as a result list."""
    docs = docs or DOCS
    texts = {}
    for d in docs:
        try:
            texts[d] = _read(d)
        except Fail as e:
            texts[d] = ""
            results_missing = {"doc": d, "claim": "", "line": 0,
                               "status": "failed", "detail": str(e)}
            yield_one = results_missing
            # a missing doc is itself a failed claim about the docs
            yield yield_one
            continue
    for d in docs:
        for i, line in enumerate(texts[d].splitlines(), 1):
            for m in MARKER.finditer(line):
                body = m.group("body")
                name = body.replace("\\|", "\x00").split("|")[0].strip()
                try:
                    got = check_claim(d, name, body, texts)
                except Stale as e:
                    got = {"status": "stale", "detail": str(e)}
                except Fail as e:
                    got = {"status": "failed", "detail": str(e)}
                yield {"doc": d, "claim": name, "line": i,
                       "status": got["status"], "detail": got["detail"]}


def report(results: list) -> str:
    n = {k: sum(1 for r in results if r["status"] == k)
         for k in ("checked", "unverified", "stale", "failed")}
    lines = [f"docs truth: {len(results)} claims marked in "
             f"{len({r['doc'] for r in results})} docs"]
    for r in results:
        if r["status"] == "failed":
            lines.append(f"FAIL  {r['doc']}:{r['line']}  {r['claim']}"
                         f"  - {r['detail']}")
    for r in results:
        if r["status"] == "unverified":
            lines.append(f"UNVERIFIED  {r['doc']}:{r['line']}  {r['claim']}"
                         f"  - {r['detail']}")
    by_doc = {}
    for r in results:
        d = by_doc.setdefault(r["doc"], {"checked": 0, "unverified": 0,
                                        "stale": 0, "failed": 0})
        d[r["status"]] += 1
    lines.append("")
    for d, c in sorted(by_doc.items()):
        lines.append(f"  {d}: {c['checked']} checked, {c['unverified']} "
                     f"unverified, {c['stale']} stale, {c['failed']} failed")
    lines.append(f"{n['checked']} claims checked and backed, "
                 f"{n['unverified']} could not be backed, "
                 f"{n['stale']} stale and needing a re-score, "
                 f"{n['failed']} failed")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="docs_truth")
    ap.add_argument("--json", default="", help="write the results here")
    ap.add_argument("--doc", default="", help="only this doc")
    a = ap.parse_args(argv)
    docs = [a.doc] if a.doc else None
    res = list(check(docs))
    print(report(res))
    # a stale marker means the document contradicts the tree, and the document
    # is what the score is read from: a green run over five claims that are no
    # longer true is worse than a red one, because the red is true.
    bad = any(r["status"] in ("failed", "stale") for r in res)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"results": res, "ok": not bad}, fh, indent=2)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
