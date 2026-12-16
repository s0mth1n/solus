"""Recall eval: one fixed set of questions, scored against the facts they need.

    cd backend && python3 -m evals.recall
    cd backend && python3 -m evals.recall --write-baseline
    cd backend && python3 -m evals.recall --baseline

WHY IT EXISTS. Everything argued about recall has been argued from single
examples - "dentist" coming back with the landlord, "who is my dentist"
needing the expansion. That catches a defect and says nothing about whether
recall is good, or whether a change made it better. This is the measurement:
one set of questions, the fact each one needs, and the same numbers every run.

WHAT IT IS NOT. It does not gate: a question that misses stays in the set and
the number is reported as it is. It does not tune recall. And it is not his
memory: the fixture store is seeded from `recall_queries.json`, which carries
the SHAPES his own store holds and invented text, so the repo holds no private
text and the score measures the mechanism rather than one particular memory.

THE NUMBERS, in the order the report prints them:
  hit@1, hit@3, hit@5  the line that answers the question, at the position
                       recall returns it (8 lines is recall's own cap)
  silent               the answer is in the store and recall returned nothing
  padding              a line that shares no word with the question and is not
                       the answer: recall's "did you mean" filler, counted
  invented             a control question whose answer was never recorded and
                       that came back with lines anyway

The exit code is 0 for a bad score and 2 for a broken set (a question pointing
at a fact that is not there): a measurement that fails on its own numbers is
a gate, and this is the baseline.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_HERE = os.path.dirname(os.path.abspath(__file__))
SET_PATH = os.path.join(_HERE, "recall_queries.json")
BASELINE_PATH = os.path.join(_HERE, "recall_baseline.json")


def _expected(case: dict) -> set:
    """The facts a question accepts as its answer: one id, or several when the
    store holds the same fact in more than one wording."""
    expect = case.get("expect")
    return {expect} if isinstance(expect, str) else set(expect or ())


def load_set(path: str = SET_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _norm(s) -> str:
    return " ".join(re.findall(r"\w+", str(s or "").lower()))


# A STOPWORD IS NOT A MATCH (main 12-18): "the" appearing in both the question
# and the line does not make the line an answer, and counting it as one hid a
# semantic probe behind a shared article. The stopwords are recall's own.
_EXTRA_STOP = frozenset("the and for but not you your his her its our their "
                        "who what when where why how did does was were are".split())


def _words(s) -> set:
    """The words that make a question a question: over two letters, minus the
    words that make everything match - recall's own stop list plus the
    question words every sentence has."""
    from solus.store import Store
    stop = set(Store._QUERY_STOP) | _EXTRA_STOP
    return {w for w in re.findall(r"\w+", str(s or "").lower())
            if len(w) > 2 and w not in stop}


def build_store(spec: dict):
    """A store holding the fixture facts, and the `now` they were written
    around. Ages are relative, so the same run tomorrow is the same run."""
    import pathlib

    from solus.store import Store
    from test_core import make_cfg

    cfg = make_cfg(pathlib.Path(tempfile.mkdtemp(prefix="solus-recall-")), [])
    store = Store(cfg.data_dir)
    now = time.time()
    for fact in spec["facts"]:
        store.remember(fact.get("kind", "fact"), fact["text"],
                       source=fact.get("source", "chat"),
                       trust=fact.get("trust", "owner"),
                       ts=now - float(fact.get("age_days", 1)) * 86400)
    # A ROW THE WRITE PATH SUPERSEDED CAN BE PUT BACK (this row): an explicit
    # correction ("I changed the gate code to 4418") is superseded as it is
    # stored, so the store never holds both values - right for the product,
    # useless for a set about what happens when it does. A fact marked
    # "restore" is made live again, with its search row, after seeding.
    for fact in spec["facts"]:
        if not fact.get("restore"):
            continue
        row = store.db.execute("SELECT id, text FROM memory WHERE text=?",
                               (fact["text"],)).fetchone()
        if row is None:
            continue
        store.db.execute("UPDATE memory SET superseded_by=NULL WHERE id=?",
                         (row["id"],))
        store.db.execute("INSERT INTO vault_fts(source, ref, text) "
                         "VALUES ('memory', ?, ?)",
                         (str(row["id"]), row["text"]))
    for person in spec.get("people", ()):
        store.db.execute(
            "INSERT INTO people(name, relation, notes, created, updated) "
            "VALUES (?,?,?,?,?)",
            (person["name"], person.get("relation", ""),
             person.get("notes", ""), now, now))
    for msg in spec.get("messages", ()):
        store.add_message("chat", msg.get("role", "user"), msg["text"])
    store.db.commit()
    return store, now


def score(store, spec: dict, now: float) -> list:
    """One row per question: where the answer came back, and what came with
    it that should not have."""
    facts = {f["id"]: f for f in spec["facts"]}
    rows = []
    for case in list(spec["cases"]) + list(spec.get("controls", ())):
        expect = case.get("expect")
        # ONE FACT IN TWO WORDINGS: `expect` is one id or a list, and a line
        # that carries any of them is the answer
        expects = [expect] if isinstance(expect, str) else list(expect or [])
        wants = [_norm(facts[e]["text"]) for e in expects if e in facts]
        want = wants[0] if wants else ""
        lines = [str(x) for x in store.recall(case["query"], now=now)]
        pos = None
        padding = []
        near = 0
        for i, line in enumerate(lines, 1):
            norm = _norm(line)
            if any(w and w in norm for w in wants):
                if pos is None:
                    pos = i
                continue
            if _words(line) & _words(case["query"]):
                near += 1
            else:
                padding.append(line)
        rows.append({
            "id": case["id"], "shape": case.get("shape", "control"),
            "query": case["query"], "expect": expect, "control": not expects,
            "pos": pos, "returned": len(lines), "padding": padding,
            "near": near,
            "no_shared_word": bool(wants) and all(
                not (_words(facts[e]["text"]) & _words(case["query"]))
                for e in expects if e in facts),
        })
    return rows


def metrics(rows: list) -> dict:
    scored = [r for r in rows if not r["control"]]
    controls = [r for r in rows if r["control"]]
    n = len(scored) or 1

    def at(k):
        return sum(1 for r in scored if r["pos"] is not None and r["pos"] <= k)

    pad_cases = [r for r in rows if r["padding"]]
    return {
        "questions": len(scored),
        "controls": len(controls),
        "hit@1": at(1), "hit@3": at(3), "hit@5": at(5),
        "hit@1_rate": round(at(1) / n, 3),
        "hit@3_rate": round(at(3) / n, 3),
        "hit@5_rate": round(at(5) / n, 3),
        "silent": sum(1 for r in scored if r["returned"] == 0),
        "padding_questions": len(pad_cases),
        "padding_lines": sum(len(r["padding"]) for r in rows),
        "invented": sum(1 for r in controls if r["returned"]),
        "answered_without_a_shared_word": sum(
            1 for r in scored if r["no_shared_word"]
            and r["pos"] is not None),
        "no_shared_word_questions": sum(1 for r in scored
                                        if r["no_shared_word"]),
    }


def report(rows: list, m: dict, quiet: bool = False) -> str:
    out = []
    if not quiet:
        out.append("per question:")
        for r in rows:
            if r["control"]:
                mark = ("INVENTED" if r["returned"] else "clean   ")
                where = (f"{r['returned']} line(s) for a question with no "
                         "answer in the store" if r["returned"] else
                         "nothing returned, and nothing was recorded")
            elif r["pos"] is None:
                mark = ("SILENT  " if r["returned"] == 0 else "MISS    ")
                where = (f"returned {r['returned']} line(s), the answer was "
                         f"not one of them")
            else:
                mark = f"HIT@{r['pos']:<4}"
                where = f"rank {r['pos']} of {r['returned']}"
            pad = (f"  +{len(r['padding'])} padding" if r["padding"] else "")
            out.append(f"  {mark} {r['id']:<20} {r['query']:<34} {where}{pad}")
        out.append("")
    out.append(f"recall eval: {m['questions']} questions, {m['controls']} "
               "controls, fixture store (invented text, his shapes)")
    out.append(f"  hit@1 {m['hit@1']}/{m['questions']} "
               f"({m['hit@1_rate']:.0%})   "
               f"hit@3 {m['hit@3']}/{m['questions']} "
               f"({m['hit@3_rate']:.0%})   "
               f"hit@5 {m['hit@5']}/{m['questions']} "
               f"({m['hit@5_rate']:.0%})")
    out.append(f"  silent {m['silent']}/{m['questions']} - the answer is in "
               "the store and recall returned nothing")
    out.append(f"  padding {m['padding_questions']}/{m['questions']} "
               f"questions came back with a line sharing no word with the "
               f"question ({m['padding_lines']} line(s) in all)")
    out.append(f"  invented {m['invented']}/{m['controls']} controls came "
               "back with lines though nothing was recorded")
    out.append(f"  answered without a shared word "
               f"{m['answered_without_a_shared_word']}/"
               f"{m['no_shared_word_questions']} - the expansion, the bridge "
               "or the vectors did the work")
    misses = [r for r in rows if not r["control"] and r["pos"] is None]
    if misses:
        out.append("")
        out.append("  the questions it did not answer, kept in the set:")
        for r in misses:
            out.append(f"    {r['id']}: {r['query']}  (needed {r['expect']}, "
                       f"returned {r['returned']})")
    return "\n".join(out)


def numbers(rows: list, m: dict) -> dict:
    return {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "metrics": m,
            "ranks": {r["id"]: r["pos"] for r in rows},
            "returned": {r["id"]: r["returned"] for r in rows}}


def load_baseline(path: str = BASELINE_PATH):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def compare(now: dict, was: dict) -> str:
    """What moved since the recorded run. A rank that got worse is named as
    worse: this is the whole point of a fixed set."""
    out = []
    keys = ("hit@1", "hit@3", "hit@5", "silent", "padding_questions",
            "padding_lines", "invented")
    old, new = was.get("metrics", {}), now["metrics"]
    out.append(f"against {was.get('at', 'the recorded run')}:")
    for k in keys:
        if k in old and old[k] != new[k]:
            out.append(f"  {k}: {old[k]} -> {new[k]}")
    for cid, pos in now["ranks"].items():
        was_pos = was.get("ranks", {}).get(cid, "gone")
        if was_pos != pos:
            out.append(f"  {cid}: rank {was_pos} -> {pos}")
    if len(out) == 1:
        out.append("  nothing moved")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m evals.recall",
                                 description="Score recall against a fixed "
                                             "set of questions.")
    ap.add_argument("--set", default=SET_PATH, help="the question set")
    ap.add_argument("--baseline", action="store_true",
                    help="also show what moved since the recorded numbers")
    ap.add_argument("--write-baseline", action="store_true",
                    help="record this run as the baseline")
    ap.add_argument("--json", default="", help="write the numbers here")
    ap.add_argument("--quiet", action="store_true", help="the summary only")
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
    print(report(rows, m, quiet=a.quiet))
    if a.baseline:
        was = load_baseline()
        print("")
        print(compare(numbers(rows, m), was) if was else
              "no recorded baseline yet - run with --write-baseline")
    if a.write_baseline:
        with open(BASELINE_PATH, "w", encoding="utf-8") as fh:
            json.dump(numbers(rows, m), fh, indent=2, sort_keys=True)
            fh.write("\n")
        print("")
        print(f"recorded as {os.path.relpath(BASELINE_PATH, _ROOT)}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(numbers(rows, m), fh, indent=2, sort_keys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
