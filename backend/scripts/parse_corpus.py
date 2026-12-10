"""Run the page parser over a corpus of stored pages and report, per page,
whether it parses and what it yields.

Stage 1 of the parse migration: the parser is not authoritative for anything
yet. This is how its bugs show up while the model path still writes the
document, and it is the cheapest check in the plan (main 12-10, AR31).

    python scripts/parse_corpus.py --store /path/solus.db
    python scripts/parse_corpus.py --dir /path/to/page-texts
    python scripts/parse_corpus.py --store ... --json out.json
"""
import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from solus import pageparse  # noqa: E402


def pages_from_store(path):
    """(name, text) for every page text this store holds."""
    out = []
    con = sqlite3.connect(path)
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(kv)")]
        kcol = "k" if "k" in cols else ("key" if "key" in cols else cols[0])
        vcol = "v" if "v" in cols else ("value" if "value" in cols else cols[1])
        for k, v in con.execute(
                f"SELECT {kcol}, {vcol} FROM kv WHERE {kcol} LIKE 'page_text:%'"):
            out.append((str(k), str(v or "")))
    finally:
        con.close()
    return out


def pages_from_dir(path):
    out = []
    for name in sorted(os.listdir(path)):
        p = os.path.join(path, name)
        if os.path.isfile(p):
            try:
                out.append((name, open(p, encoding="utf-8",
                                       errors="replace").read()))
            except OSError:
                continue
    return out


def report(pages):
    out = []
    for name, text in pages:
        res = pageparse.parse_page(text)
        rows = []
        for r in res.rows:
            rows.append({
                "flight": r.flight,
                "dep": r.cells["dep"].text if "dep" in r.cells else None,
                "arr": r.cells["arr"].text if "arr" in r.cells else None,
                "prices": [c.text for c in r.prices],
                "duration": (r.cells["duration"].text
                             if "duration" in r.cells else None),
                "stops": r.cells["stops"].text if "stops" in r.cells else None,
                "airline": (r.cells["airline"].text
                            if "airline" in r.cells else None),
                "problems": pageparse.check_row(r, text),
            })
        printed = sum(1 for r in rows if not r["problems"])
        problems = [p for r in rows for p in r["problems"]]
        # the flag is the thing a reader of this harness acts on, so it says
        # what happened: "ok" only when every row the page produced printed.
        # It used to say "ok" whenever the page recorded no unread line,
        # which printed "ok" over four pages the parser could not read
        # (main 12-10, AR31 stage 2)
        if rows and printed == len(rows) and not res.unread:
            flag = "ok"
        elif printed:
            flag = "PARTIAL"
        else:
            flag = "UNREAD"
        out.append({
            "page": name[:80],
            "chars": len(text),
            "rows": len(res.rows),
            "printable": printed,
            "flagged": len(rows) - printed,
            "loose": len(res.loose),
            "ambiguous": [{"flight": f, "why": w}
                          for _n, f, w in res.ambiguous[:6]],
            "flag": flag,
            "unread": [w for _n, w in res.unread][:6],
            "reader_sentence": pageparse.reader_sentence(
                res, printed=printed, problems=problems),
            "detail": rows[:20],
        })
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--store")
    ap.add_argument("--dir")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    if a.store:
        pages = pages_from_store(a.store)
    elif a.dir:
        pages = pages_from_dir(a.dir)
    else:
        ap.error("give --store or --dir")
    got = report(pages)
    total_rows = sum(p["rows"] for p in got)
    printable = sum(p["printable"] for p in got)
    print(f"{len(got)} pages, {total_rows} rows parsed, "
          f"{printable} printable, "
          f"{sum(p['flagged'] for p in got)} flagged, "
          f"{sum(1 for p in got if p['unread'])} pages with unread rows")
    for p in got:
        print(f"  {p['flag']:8} rows={p['rows']:3} printable={p['printable']:3} "
              f"flagged={p['flagged']:3} loose={p['loose']:3} {p['page']}")
        if p["unread"]:
            print(f"           unread: {p['unread'][0]}")
        if p["reader_sentence"]:
            print(f"           says: {p['reader_sentence']}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(got, fh, indent=1)
        print("wrote", a.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
