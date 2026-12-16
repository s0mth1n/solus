"""The ranking eval: the same candidates, three orderings, and what changes.

    cd backend && python3 -m evals.recall_ranking

THE FIRST SET CANNOT MEASURE THE WEIGHTS. Almost every question in
evals/recall has one candidate, so there is nothing for a weighting to
reorder - it was tried, and the inversion count came out zero. This set is the
opposite: every question has at least two rows that could answer it, so the
weighting has something to decide. Four kinds of competition, and every value
invented: two facts about one person, a correction with both values still in
the store, a near miss that shares a word and is not the answer, and an old
fact against a new one about the same subject.

WHAT IS COMPARED. The same candidate list, ordered three ways:
  as ranked now   0.5 relevance + 0.3 recency (30 day half-life) + 0.2 trust
  relevance-first rel, then trust
  recency-first   rec, then rel
and for each: hit@1, hit@3, and which questions change their answer.

WHAT IT MEASURES AND WHAT IT DOES NOT. It measures the ranking stage - the
relevance, recency and trust recall itself reports through explain - because
that is the stage the weights control. The passes after it (conflict
resolution, joining two facts about one person, sibling insertion) are held
constant and are not re-ranked here, so a correction question can look like a
weights problem when the conflict pass is what settles it in the answer a
person actually sees. It changes no weight and it does not gate: a number is
reported, not enforced.
"""
import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from .recall import _expected, _norm, build_store  # noqa: E402

_HERE = os.path.dirname(os.path.abspath(__file__))
SET_PATH = os.path.join(_HERE, "recall_ranking_queries.json")

ORDERINGS = ("as ranked now", "relevance-first", "recency-first")


def load_set(path: str = SET_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def order(cands: list, how: str) -> list:
    """The same candidates in one of the three orders. Ties keep a stable
    order so two runs of the same set are the same run."""
    if how == "as ranked now":
        return sorted(cands, key=lambda s: (-s["score"], s["id"]))
    if how == "relevance-first":
        return sorted(cands, key=lambda s: (-s["rel"], -s["tw"], s["id"]))
    if how == "recency-first":
        return sorted(cands, key=lambda s: (-s["rec"], -s["rel"], s["id"]))
    raise ValueError(f"no such ordering: {how}")


def _hit(text: str, expects: set, facts: dict) -> bool:
    norm = _norm(text)
    return any(_norm(facts[e]["text"]) in norm for e in expects if e in facts)


def _which(text: str, facts: dict) -> str:
    """Which fact this row is, for the report: a memory id means nothing to a
    reader, and "which row won" is the whole point of the comparison."""
    norm = _norm(text)
    for fid, fact in facts.items():
        if _norm(fact["text"]) and _norm(fact["text"]) in norm:
            return fid
    return "other"


def score(store, spec: dict, now: float) -> list:
    """One row per question: how many rows competed, and what each ordering
    put first."""
    facts = {f["id"]: f for f in spec["facts"]}
    rows = []
    for case in spec["cases"]:
        expects = _expected(case)
        explain: dict = {}
        lines = [str(x) for x in store.recall(case["query"], now=now,
                                              explain=explain)]
        cands = explain.get("scored") or []
        answers = {}
        for how in ORDERINGS:
            ordered = order(cands, how)
            top = ordered[0] if ordered else None
            answers[how] = {
                "top": _which(str(top["row"]["text"]), facts) if top else None,
                "hit@1": bool(top) and _hit(str(top["row"]["text"]), expects,
                                            facts),
                "hit@3": any(_hit(str(c["row"]["text"]), expects, facts)
                             for c in ordered[:3]),
            }
        # AS ANSWERED: the first line recall actually returns, which is the
        # stage AFTER the three orderings - the conflict pass and the joins. It
        # is here because this set found a defect the orderings could not show:
        # a correction in different words was ranked as the old value and the
        # answer a person saw was wrong for a reason that lives after ranking.
        # Without this column the instrument cannot see that class at all.
        rows.append({"id": case["id"], "shape": case.get("shape", ""),
                     "query": case["query"], "expect": sorted(expects),
                     "candidates": len(cands), "returned": len(lines),
                     "as_answered": bool(lines) and _hit(lines[0], expects,
                                                         facts),
                     "answered_first": (_which(lines[0], facts)
                                        if lines else None),
                     "answers": answers})
    return rows


def metrics(rows: list) -> dict:
    out = {"questions": len(rows), "orderings": {}}
    for how in ORDERINGS:
        out["orderings"][how] = {
            "hit@1": sum(1 for r in rows if r["answers"][how]["hit@1"]),
            "hit@3": sum(1 for r in rows if r["answers"][how]["hit@3"]),
        }
    out["as_answered"] = {
        "hit@1": sum(1 for r in rows if r["as_answered"]),
        "differs_from_ranking": [r["id"] for r in rows
                                 if r["answered_first"]
                                 != r["answers"]["as ranked now"]["top"]],
    }
    changed = [r["id"] for r in rows
               if len({r["answers"][h]["top"] for h in ORDERINGS}) > 1]
    out["changed"] = changed
    out["changed_count"] = len(changed)
    out["candidates_median"] = (sorted(r["candidates"] for r in rows)
                                [len(rows) // 2] if rows else 0)
    out["questions_with_one_candidate"] = [
        r["id"] for r in rows if r["candidates"] < 2]
    return out


def report(rows: list, m: dict) -> str:
    out = []
    w = max(len(h) for h in ORDERINGS) + 2
    out.append(f"ranking eval: {m['questions']} questions, median "
               f"{m['candidates_median']} competing rows each")
    out.append(f"  {'ordering':<{w}}{'hit@1':>8}{'hit@3':>8}")
    for how in ORDERINGS:
        got = m["orderings"][how]
        out.append(f"  {how:<{w}}{got['hit@1']:>4}/{m['questions']:<3}"
                   f"{got['hit@3']:>4}/{m['questions']:<3}")
    out.append(f"  questions whose first answer changes between the "
               f"orderings: {m['changed_count']}/{m['questions']}")
    out.append(f"  as answered (after the conflict pass and the joins): "
               f"{m['as_answered']['hit@1']}/{m['questions']}"
               + (f", and it differs from the ranking on "
                  f"{', '.join(m['as_answered']['differs_from_ranking'])}"
                  if m['as_answered']['differs_from_ranking'] else ""))
    if m["questions_with_one_candidate"]:
        out.append("  QUESTIONS WITH NOTHING COMPETING (this set is for the "
                   "opposite): " + ", ".join(m["questions_with_one_candidate"]))
    if m["changed"]:
        out.append("")
        for r in rows:
            tops = {h: r["answers"][h]["top"] for h in ORDERINGS}
            if len(set(tops.values())) > 1:
                out.append(f"    {r['id']:<20} " + "  ".join(
                    f"{h.split('-')[0]}={tops[h]}" for h in ORDERINGS))
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python3 -m evals.recall_ranking",
        description="Compare three orderings on questions that reorder.")
    ap.add_argument("--set", default=SET_PATH)
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)
    spec = load_set(a.set)
    facts = {f["id"] for f in spec["facts"]}
    broken = [c["id"] for c in spec["cases"]
              if not _expected(c).issubset(facts)]
    if broken:
        print("the set is broken - these questions point at a fact that is "
              "not in the fixture: " + ", ".join(broken))
        return 2
    store, now = build_store(spec)
    try:
        rows = score(store, spec, now)
    finally:
        store.close()
    m = metrics(rows)
    print(report(rows, m))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"metrics": m, "rows": rows}, fh, indent=2, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
