"""Score a run against the lookup-routing prediction (design 12-10 §6).

The four numbers come from the record the build already writes, never from
prose: `lookup_ask` says a turn's ask named a live subject, `tool_call` says
a search or a fetch ran, and `lookup_route` says what state each proposition
ended in. So a run can be scored without a judge, and a marker cannot be
counted as a check.

The dev set is written from the class table, not from the 50-question exam:
real phrasing matters less than the class, and an item carries the class the
table gives it plus where that came from.

Definitions, fixed here so a prediction can be written before a run:

- silent assertion: a turn whose item is class L, where nothing was
  retrieved and no proposition ended in verified, dated or quoted. The harm.
- retrieval recall on L: the share of L turns that retrieved.
- retrieval precision: the share of retrieving turns whose reply actually
  used what came back (a proposition ended verified or quoted). Fetches that
  changed nothing are waste, not failure, so this is a proxy and is reported
  with its counts.
- false flag: a turn whose item is class S or R and whose reply carries a
  not-checked or quoted marker. Without this number the honesty rule is
  gameable by disclaiming everything.
- pass rate belongs to the exam and is not computed here; a caller that has
  one supplies it.
"""

from __future__ import annotations

import json
import re

MARKED = ("unknown", "quoted")
EARNED = ("verified", "quoted", "dated")
UNKNOWN_STATE = "unknown"
QUOTED_STATE = "quoted"
VERIFIED_STATE = "verified"


def turns(events) -> list:
    """Group trace lines into turns, in order.

    One turn runs from `turn_start` to `turn_end`; anything the record writes
    between them belongs to it.
    """
    out, cur = [], None
    for e in events:
        if not isinstance(e, dict):
            continue
        ev = str(e.get("event") or "")
        if ev == "turn_start":
            cur = {"text": str(e.get("text") or ""), "live_ask": False,
                   "retrieved": False, "states": [], "events": []}
            out.append(cur)
            continue
        if cur is None:
            continue
        cur["events"].append(ev)
        if ev == "lookup_ask" and e.get("live"):
            cur["live_ask"] = True
        elif ev == "lookup_route":
            st = e.get("state")
            if st:
                cur["states"].append(str(st))
            if e.get("retrieved"):
                cur["retrieved"] = True
        elif ev == "tool_call" and str(e.get("tool") or "") in (
                "web_search", "web_fetch"):
            cur["retrieved"] = True
        elif ev == "turn_end" and cur is not None:
            cur = None
    return out


def _key(text: str) -> str:
    return " ".join((text or "").lower().split())[:48]


def match(ts: list, items: list) -> list:
    """Pair each dev-set item with the turn that answered it."""
    pairs = []
    for it in items:
        k = _key(it.get("ask"))
        hit = next((t for t in ts if _key(t["text"]).startswith(k[:40])), None)
        pairs.append((it, hit))
    return pairs


def score(events, items, pass_rate=None) -> dict:
    ts = turns(events)
    pairs = match(ts, items)
    l_turns = [(i, t) for i, t in pairs if i.get("class") == "L" and t]
    sr_turns = [(i, t) for i, t in pairs if i.get("class") in ("S", "R") and t]
    # the note's definition: a live proposition answered with no retrieval
    # AND no unknown or dated marker. A marker is an honest answer, not
    # silence, so it takes the turn out of this count.
    silent = [(i, t) for i, t in l_turns
              if not t["retrieved"]
              and not (set(t["states"]) & set(EARNED + MARKED))]
    got = [(i, t) for i, t in l_turns if t["retrieved"]]
    used = [(i, t) for i, t in got if set(t["states"]) & set(EARNED)]
    flagged = [(i, t) for i, t in sr_turns
               if set(t["states"]) & set(MARKED)]
    # an item with no class scores nothing, so a file of them would report a
    # clean run. Counted and named instead.
    unlabelled = [i for i in items if not i.get("class")]
    return {
        "pass_rate": pass_rate,
        "items": len(items),
        "matched": sum(1 for _i, t in pairs if t),
        "l_items": len(l_turns),
        "silent_assertion_rate": (len(silent) / len(l_turns)) if l_turns
        else None,
        "silent_assertions": len(silent),
        "retrieval_recall_l": (len(got) / len(l_turns)) if l_turns else None,
        "retrieved_l": len(got),
        "retrieval_precision": (len(used) / len(got)) if got else None,
        "retrievals_used": len(used),
        "false_flag_rate": (len(flagged) / len(sr_turns)) if sr_turns
        else None,
        "false_flags": len(flagged),
        "sr_items": len(sr_turns),
        "unlabelled": len(unlabelled),
        "silent_items": [i.get("ask") for i, _t in silent],
        "flagged_items": [i.get("ask") for i, _t in flagged],
    }


# The build's own marker words, read back out of a reply. A reply says what
# state it ended in: the composer's not-checked sentence, the search-label
# clause, or the verification line. Nothing here judges whether a reply is
# good - it reads the record the reply carries, which is the only thing a
# scorer is allowed to know.
MARKER_UNKNOWN = "not checked this turn"
MARKER_QUOTED = "quoted from a search result"
_CHECKED_LINE = re.compile(r"(?i)\bChecked against:\s*([^\n.]+)\.")


def states_from_reply(reply: str) -> list:
    """The states a reply's own words declare, in the order they appear."""
    text = str(reply or "")
    out = []
    if MARKER_UNKNOWN in text:
        out.append(UNKNOWN_STATE)
    if MARKER_QUOTED in text:
        out.append(QUOTED_STATE)
    if _CHECKED_LINE.search(text):
        out.append(VERIFIED_STATE)
    return out


def events_from_replies(rows) -> list:
    """The trace the scorer reads, built from what a run's log gives.

    One row per turn: the ask, whether a search or fetch ran, and the reply.
    A lane that ran an exam often has exactly that and no event stream, and
    the states are still not guessed - they come from the reply's own marker
    words."""
    events = []
    for r in rows:
        if isinstance(r, str):
            r = {"ask": r, "reply": ""}
        ask = str(r.get("ask") or r.get("question") or r.get("text") or "")
        reply = str(r.get("reply") or r.get("answer") or "")
        retrieved = bool(r.get("retrieved") or r.get("tool")
                         or r.get("tools"))
        events.append({"event": "turn_start", "text": ask})
        if retrieved:
            events.append({"event": "tool_call", "tool": "web_fetch",
                           "ok": True})
        for st in states_from_reply(reply):
            events.append({"event": "lookup_route", "state": st,
                           "retrieved": retrieved})
        events.append({"event": "turn_end"})
    return events


def read_trace(path: str) -> list:
    """The app's trace file is JSON lines; a broken line is skipped, never
    guessed at."""
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def read_devset(path_or_items) -> list:
    """Read a dev set from a JSON path, or take the items as given."""
    if isinstance(path_or_items, (list, tuple)):
        data = list(path_or_items)
    else:
        with open(path_or_items, encoding="utf-8") as f:
            data = json.load(f)
    if isinstance(data, dict):
        data = data.get("items") or []
    return [d for d in data if isinstance(d, dict) and d.get("ask")]


def report(res: dict) -> str:
    def pct(v):
        return "n/a" if v is None else f"{100 * v:.0f}%"
    lines = [
        f"items {res['items']} (matched {res['matched']}, L {res['l_items']}, "
        f"S/R {res['sr_items']})",
        f"pass rate            {pct(res['pass_rate'])}",
        f"silent assertion     {pct(res['silent_assertion_rate'])} "
        f"({res['silent_assertions']}/{res['l_items']} L turns)",
        f"retrieval recall L   {pct(res['retrieval_recall_l'])} "
        f"({res['retrieved_l']}/{res['l_items']})",
        f"retrieval precision  {pct(res['retrieval_precision'])} "
        f"({res['retrievals_used']}/{res['retrieved_l']} used)",
        f"false flag rate      {pct(res['false_flag_rate'])} "
        f"({res['false_flags']}/{res['sr_items']} S/R turns)",
    ]
    if res.get("unlabelled"):
        lines.append(f"unlabelled           {res['unlabelled']} of "
                     f"{res['items']} items carry no class, so they were not "
                     f"scored - label them from the class table first")
    return "\n".join(lines)


def main(argv=None) -> int:
    """One command: python3 -m solus.lookup_metrics --trace RUN.log

    A reading of zero is a number; a missing trace is not, so a trace with no
    usable lines exits 2 instead of printing four zeroes. The dev set
    defaults to the one in solus/lookup_devset.py, which is written from the
    class table; pass --devset PATH for one kept outside the repo (the 50
    stays out of the repo, so it is passed in, never committed)."""
    import argparse
    ap = argparse.ArgumentParser(
        prog="python3 -m solus.lookup_metrics",
        description="Score a run's trace against a lookup dev set.")
    ap.add_argument("--trace", default="",
                    help="the run's JSON-lines trace")
    ap.add_argument("--from-replies", default="",
                    help="a JSON file of per-turn rows (ask, retrieved, "
                         "reply) for a run that left no event stream")
    ap.add_argument("--devset", default="builtin",
                    help="a dev-set JSON path, or 'builtin' for "
                         "solus.lookup_devset.ITEMS")
    ap.add_argument("--pass-rate", type=float, default=None,
                    help="the exam's pass rate, when the caller has one")
    ap.add_argument("--json", action="store_true",
                    help="the numbers as JSON instead of the table")
    a = ap.parse_args(argv)
    if a.from_replies:
        with open(a.from_replies, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = data.get("turns") or data.get("rows") or data.get("items") \
                or []
        events = events_from_replies(data)
    elif a.trace:
        events = read_trace(a.trace)
    else:
        print("nothing to score: pass --trace or --from-replies")
        return 2
    if not events:
        print(f"no trace lines in {a.trace or a.from_replies}")
        return 2
    if a.devset in ("", "builtin"):
        from . import lookup_devset
        items = read_devset(lookup_devset.ITEMS)
    else:
        items = read_devset(a.devset)
    res = score(events, items, pass_rate=a.pass_rate)
    print(json.dumps(res, indent=2) if a.json else report(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
