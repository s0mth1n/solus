#!/usr/bin/env python3
"""Every count docs/COMPARISON.md states, computed from its own rows.

THE BOARD'S NUMBERS ARE NOT TYPED (owner's rule, 12-20). A count that a person
types is a count that stops being true quietly: the headline read 122.5 points
of 227 across 106 rows while the table scored 121.5 of 225 across 105, the
completion sentence named a head that no longer had the table it described,
and none of it failed, because a sentence is not compared to anything unless
something compares it.

This is that comparison, in one command, so the answer to "does the board
agree with itself" is not a search through a suite:

    backend/scripts/board_counts.py            # every figure, computed
    backend/scripts/board_counts.py --check    # exit 1 if any disagree
    backend/scripts/board_counts.py --json     # the same, for a machine

IT REFUSES RATHER THAN GUESSING. A matrix row that is not nine cells, a
verdict the scorer cannot read, a sentence that has changed shape or gone
missing: each is exit 2 with the reason, never a number computed from a file
it could only partly read. The row-144 stray pipe is the case that taught
this - the row left the matrix without a word, the totals still closed, and
the published sentence still described a board that no longer existed.

Exit codes: 0 every figure agrees, 1 a figure disagrees, 2 it could not
compute and is saying so.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import score_audit as A  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(HERE))
DOC = os.path.join(ROOT, "docs", "COMPARISON.md")


class CannotCompute(Exception):
    """The file could not be read well enough to put a number on it."""


def read_doc(path=None):
    path = path or DOC
    try:
        return open(path, encoding="utf-8").read()
    except OSError as e:
        raise CannotCompute(f"cannot read {path}: {e}")


def _blocks(doc):
    """The document's tables, as (column count, [(line number, line)]).

    COMPARISON.md holds more than one table, and the master list of agents has
    a numeric first cell too, so a row is only a matrix row when it sits in a
    table whose own separator declares nine columns. Scanning the whole file
    for "starts with a number" refuses the master list, which is a table about
    the file rather than the file being wrong.
    """
    lines = doc.splitlines()
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        sep = (line.strip().startswith("|") and c and
               all(x and set(x) <= set("-: ") for x in c))
        if sep:
            block, j = [], i + 1
            while j < len(lines) and lines[j].strip().startswith("|"):
                block.append((j + 1, lines[j]))
                j += 1
            out.append((len(c), block))
            i = j
            continue
        i += 1
    return out


def rows_or_refuse(doc):
    """The matrix's rows, or a refusal naming what could not be read.

    rows_of on its own keeps the lines whose cell count is exactly nine, so a
    row that lost a cell - or gained one, as row 144 did when its claim marker
    lost its opener and became a cell - leaves the table without a word and
    the totals still close. This refuses instead, and names the row.
    """
    bad = []
    for width, block in _blocks(doc):
        if width != A.COLS:
            continue
        for n, line in block:
            c = A.cells(line)
            if c and c[0].isdigit() and len(c) != A.COLS:
                bad.append("row %s has %d cells at line %d"
                           % (c[0], len(c), n))
    if bad:
        raise CannotCompute("a matrix row is not %d cells, so no total can be "
                            "trusted: %s" % (A.COLS, "; ".join(bad[:5])))
    try:
        rows = A.rows_of(doc)
    except ValueError as e:
        # rows_of refuses a row that cannot be read (12-19) with ValueError;
        # here that is a document we could not compute from, not a crash.
        raise CannotCompute(str(e))
    if not rows:
        raise CannotCompute("no matrix rows found: the table's shape changed")
    return rows


def stated(doc, pattern, what):
    """One figure the document states, or a refusal saying it is missing."""
    m = re.search(pattern, doc)
    if not m:
        raise CannotCompute("%s is missing or has changed shape" % what)
    return m


def figures(doc):
    """What the table says, and what the document says it says."""
    rows = rows_or_refuse(doc)
    try:
        n = A.document_numbers(doc)
    except ValueError as e:
        raise CannotCompute(str(e))

    raw = {}
    for line in doc.splitlines():
        c = A.cells(line)
        if len(c) == A.COLS and c[0].isdigit():
            raw.setdefault(c[0], line)

    head = stated(doc, r"\*\*([\d.]+) points of a possible (\d+), across "
                       r"(\d+) scored rows\*\*", "the headline")
    score = stated(doc, r"score ([\d.]+) out of 100", "the score clause")
    count = stated(doc, r"the board carries (\d+) rows, (\d+) of them scored",
                   "the row-count sentence")
    evidence = stated(doc, r"\*\*(\d+) of the (\d+) scored rows name their "
                           r"evidence", "the evidence sentence")
    markers = stated(doc, r"there are (\d+) claim markers across (\d+) rows",
                     "the marker sentence")
    comp = stated(doc, r"(?m)^- \*\*(\d+) of the (\d+) rows Solus is "
                       r"supposed to do are built with a test named on the "
                       r"row\*\* \(completion count at `([0-9a-f]{7,40})`",
                  "the completion sentence")

    said = {
        "points": float(head.group(1)),
        "weight": int(head.group(2)),
        "scored": int(head.group(3)),
        "score": float(score.group(1)),
        "rows": int(count.group(1)),
        "rows_scored": int(count.group(2)),
        "evidence": int(evidence.group(1)),
        "evidence_of": int(evidence.group(2)),
        "markers": int(markers.group(1)),
        "marker_rows": int(markers.group(2)),
        "completion_built": int(comp.group(1)),
        "completion_of": int(comp.group(2)),
        "completion_at": comp.group(3),
    }

    doc_line = next((l.strip() for l in doc.splitlines()
                     if l.startswith("- **%s of the %s rows Solus is "
                                     "supposed to do"
                                     % (comp.group(1), comp.group(2)))),
                    None)
    expected_line = A.completion_sentence(rows, raw, at=comp.group(3))

    computed = {
        "points": n["points"],
        "weight": n["weight"],
        "scored": n["scored"],
        "score": n["score"],
        "rows": n["rows"],
        "rows_scored": n["scored"],
        "evidence": n["scored_with_marker"],
        "evidence_of": n["scored"],
        "markers": n["markers"],
        "marker_rows": n["marker_rows"],
        "completion_built": int(re.search(r"\*\*(\d+) of the (\d+) rows",
                                          expected_line).group(1)),
        "completion_of": int(re.search(r"\*\*(\d+) of the (\d+) rows",
                                       expected_line).group(2)),
        "completion_at": comp.group(3),
    }
    return {"said": said, "computed": computed, "doc_line": doc_line,
            "expected_line": expected_line, "orphans": n["orphan_markers"],
            "off_row": n["markers_off_their_row"]}


def check(doc=None):
    """Every disagreement, each naming the figure and both numbers.

    An empty list means the document and its table agree. Anything that could
    not be read is raised, not returned as agreement.
    """
    doc = doc if doc is not None else read_doc()
    f = figures(doc)
    said, got = f["said"], f["computed"]
    out = []
    for key in ("points", "weight", "scored", "score", "rows", "evidence",
                "markers", "marker_rows", "completion_built",
                "completion_of"):
        if said[key] != got[key]:
            out.append("%s: the document says %s, the table computes %s"
                       % (key, said[key], got[key]))
    if f["doc_line"] != f["expected_line"]:
        out.append("the completion sentence is not the one its own figures "
                   "generate at %s" % said["completion_at"])
    if f["orphans"]:
        out.append("markers naming a row the table does not have: %s"
                   % f["orphans"])
    if f["off_row"]:
        out.append("markers sitting on a row they do not name: %s"
                   % f["off_row"][:5])
    return out


def main(argv):
    path = None
    mode = "print"
    for a in argv:
        if a == "--check":
            mode = "check"
        elif a == "--json":
            mode = "json"
        elif a.startswith("-"):
            print("unknown option %s" % a, file=sys.stderr)
            return 2
        else:
            path = a
    try:
        doc = read_doc(path)
        f = figures(doc)
        bad = check(doc)
    except CannotCompute as e:
        print("cannot compute the board's figures: %s" % e, file=sys.stderr)
        return 2

    if mode == "json":
        print(json.dumps({"said": f["said"], "computed": f["computed"],
                          "disagreements": bad}, indent=2))
    else:
        for key, val in f["computed"].items():
            print("%-16s %s" % (key, val))
        for line in bad:
            print("DISAGREES: %s" % line)
    if bad:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
