"""Turn an exam file into a dev set the scorer can read.

The exam stays out of the repo (design note 12-10 section 6), so this takes
it by path and writes the scorer's shape beside it. What it will not do is
invent a label: the class is the prediction under test, so the labels come
in as a separate file, and a question with no label stays unlabelled and is
counted as such rather than guessed.

The validation is the point. A label naming a class the table does not have
is a typo that would silently drop the item from every rate, and an L item
with no band is a band that would be guessed at scoring time, so both fail
loudly here instead.
"""
from __future__ import annotations

import json

from .lookup import BANDS, CLASSES


def read_exam(path: str) -> list:
    """The questions of an exam file, in order: [{id, question, ...}]."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    qs = data.get("questions") if isinstance(data, dict) else data
    out = []
    for q in qs or []:
        if not isinstance(q, dict):
            continue
        text = str(q.get("question") or q.get("ask") or "").strip()
        if not text:
            continue
        out.append({"id": str(q.get("id") or q.get("n") or ""),
                    "ask": text,
                    "category": str(q.get("category") or ""),
                    "pass_rule": str(q.get("pass") or q.get("pass_rule")
                                     or "")})
    return out


def read_labels(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and "labels" in data:
        data = data["labels"]
    return {str(k): dict(v) for k, v in (data or {}).items()
            if isinstance(v, dict)}


def to_devset(exam: list, labels: dict) -> list:
    """Exam questions as dev-set items, labelled from `labels`.

    Raises ValueError for a label that cannot be scored: an unknown class, a
    band on a class that has none, an L with no band, or an id the exam does
    not carry."""
    known = {q["id"] for q in exam}
    for qid in labels:
        if qid not in known:
            raise ValueError(f"label for {qid!r}, which the exam does not have")
    items = []
    for q in exam:
        lab = labels.get(q["id"]) or {}
        cls = str(lab.get("class") or "").strip().upper()
        band = str(lab.get("band") or "").strip().lower()
        if cls:
            if cls not in CLASSES:
                raise ValueError(
                    f"{q['id']}: class {cls!r} is not in the table "
                    f"({', '.join(sorted(CLASSES))})")
            if band and band not in BANDS:
                raise ValueError(f"{q['id']}: band {band!r} is not in the table")
            if cls == "L" and not band:
                raise ValueError(f"{q['id']}: an L item needs a band")
            if cls != "L" and band:
                raise ValueError(f"{q['id']}: {cls} has no band")
        items.append({"ask": q["ask"], "class": cls, "band": band,
                      "why": str(lab.get("why") or ""),
                      "exam_id": q["id"], "exam_category": q["category"]})
    return items


def write(path: str, items: list, about: str = "") -> int:
    payload = {"_about": about or (
        "An exam turned into a dev set. class, band and why are the "
        "class-table reading of each question, written before the run was "
        "scored; an empty class means nobody labelled it."),
        "items": items}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return len(items)


def main(argv=None) -> int:
    """python3 -m solus.lookup_exam --exam exam.json --labels labels.json \\
    --out devset.json"""
    import argparse
    ap = argparse.ArgumentParser(
        prog="python3 -m solus.lookup_exam",
        description="Turn an exam file into a scorer dev set.")
    ap.add_argument("--exam", required=True)
    ap.add_argument("--labels", required=True,
                    help="id -> {class, band, why}; kept outside the repo")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        items = to_devset(read_exam(a.exam), read_labels(a.labels))
    except ValueError as e:
        print(f"cannot label this exam: {e}")
        return 2
    n = write(a.out, items)
    unlabelled = sum(1 for i in items if not i["class"])
    print(f"{n} items written to {a.out}, {unlabelled} unlabelled")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
