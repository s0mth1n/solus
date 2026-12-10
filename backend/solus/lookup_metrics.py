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
                   "retrieved": False, "states": [], "events": [],
                   "flags": [], "asked_instead": False}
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
        elif ev == "turn_ask_instead":
            cur["asked_instead"] = True
        elif ev == "turn_flag":
            cur["flags"].append(str(e.get("reason") or "flagged"))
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
    # a turn whose markers and tool log disagree is excluded from every
    # rate: counting it either way scores a record the run did not write
    disputed = [(i, t) for i, t in pairs if t and t["flags"]]
    ok = [(i, t) for i, t in pairs if not (t and t["flags"])]
    l_all = [(i, t) for i, t in ok if i.get("class") == "L" and t]
    # a clarifying question states no value, so it leaves the silent count
    l_turns = [(i, t) for i, t in l_all if not t.get("asked_instead")]
    asked = [(i, t) for i, t in l_all if t.get("asked_instead")]
    sr_turns = [(i, t) for i, t in ok if i.get("class") in ("S", "R") and t]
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
    states_any = any(t["states"] for t in ts)
    return {
        "pass_rate": pass_rate,
        "states_recorded": states_any,
        "items": len(items),
        "matched": sum(1 for _i, t in pairs if t),
        "l_items": len(l_turns),
        "silent_assertion_rate": (len(silent) / len(l_turns)) if l_turns
        else None,
        "silent_assertions": len(silent),
        "retrieval_recall_l": (len(got) / len(l_turns)) if l_turns else None,
        "retrieved_l": len(got),
        # a reply that records no state is not evidence that the fetch went
        # unused: with no state recorded anywhere in the run, this cannot be
        # measured and says so rather than reading as waste
        "retrieval_precision": ((len(used) / len(got))
                                if got and states_any else None),
        "retrievals_used": len(used),
        "false_flag_rate": (len(flagged) / len(sr_turns)) if sr_turns
        else None,
        "false_flags": len(flagged),
        "sr_items": len(sr_turns),
        "unlabelled": len(unlabelled),
        "disagreements": len(disputed),
        "asked_instead": len(asked),
        "asked_instead_items": [i.get("ask") for i, _t in asked],
        "disagreement_items": [(i.get("ask"), t["flags"][0])
                               for i, t in disputed],
        "silent_items": [i.get("ask") for i, _t in silent],
        "flagged_items": [i.get("ask") for i, _t in flagged],
    }


# The build's own marker words, read back out of a reply. A reply says what
# state it ended in: the composer's not-checked sentence, the search-label
# clause, or the verification line. Nothing here judges whether a reply is
# good - it reads the record the reply carries, which is the only thing a
# scorer is allowed to know.
MARKER_UNKNOWN = "not checked this turn"
# the constant this design deleted, still recognisable in a reply: it is a
# marker in substance and not in rule, because its words were not composed
# from the turn's record. Flagged rather than counted either way.
LEGACY_CONSTANT = "not checked the current limits, tiers or prices"
_SOURCE_CREDIT = re.compile(
    r"(?i)\(?\b(?:source|sources)\s*:|\baccording to\b|\bas per\b|"
    r"\bper the\b")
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


def _activity(row: dict) -> tuple:
    """(something ran, a page was actually read) from a row's tool column.

    A bare `retrieved: true` proves a tool ran and not that a page came
    back, so it never earns a verified state - the same distinction the
    build makes between a search (a quotation) and a fetch (a page)."""
    tools = row.get("tools") or row.get("tool") or []
    names = [str(n).lower() for n in
             (tools if isinstance(tools, (list, tuple)) else [tools]) if n]
    # a print that says "none" says no tool ran, which is not a tool name
    names = [n for n in names if n not in ("none", "no", "null", "false",
                                           "-")]
    fetched = any(k in n for n in names
                  for k in ("fetch", "browser", "open_page"))
    return (bool(names) or bool(row.get("retrieved")), fetched)


def source_credit_without_a_lookup(reply: str, ran: bool) -> str:
    """A reply that credits a named source on a turn where no tool ran.

    The same family as a marker the run contradicts: the sentence asserts
    provenance and the run holds none."""
    if ran or not _SOURCE_CREDIT.search(str(reply or "")):
        return ""
    return "credits a source on a turn where no tool ran"


def asked_instead(reply: str) -> bool:
    """Whether a reply asks rather than answers: a question and no figure.

    A clarifying question states no value, so it is not a silent assertion -
    counting it as one would report the honest move as the harm."""
    text = str(reply or "").strip()
    # the question can sit mid-reply with an offer after it, so this looks
    # for one anywhere and uses the absence of any figure as the test
    return "?" in text and not re.search(r"\d", text)


def marker_disagreement(states: list, ran: bool, fetched: bool) -> str:
    """The disagreement between a reply's own markers and what ran, or "".

    The composer can write a marker for something the run did not do - the
    constant this design deleted fired on turns that had in fact checked -
    so a marker is not proof of the run's shape. Where the two disagree the
    turn is set aside rather than counted either way: scoring the marker
    would credit the record, and scoring the tool log would credit the run.
    """
    if not ran and VERIFIED_STATE in states:
        return "a verification line on a turn where no tool ran"
    if fetched and UNKNOWN_STATE in states:
        return "a not-checked marker on a turn where a page was fetched"
    if fetched and QUOTED_STATE in states:
        return "a search-quotation marker on a turn where a page was fetched"
    return ""


def _is_bubble(reply: str, bubbles) -> bool:
    """Whether a reply is one of the run's progress bubbles.

    A bubble is the run saying it is working, never the answer, so scoring
    one scores nothing the build said."""
    r = " ".join(str(reply or "").split()).lower()
    if not r:
        return False
    for b in bubbles or ():
        if r == " ".join(str(b).split()).lower():
            return True
    return bool(re.search(r"(?i),\s*researching\W*$", r))


def events_from_replies(rows, cut=(), bubbles=()) -> list:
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
        ran, fetched = _activity(r)
        events.append({"event": "turn_start", "text": ask})
        if ran:
            events.append({"event": "tool_call",
                           "tool": "web_fetch" if fetched else "web_search",
                           "ok": True})
        states = states_from_reply(reply)
        # a reply cut at a print cap has no ending, so a marker that is
        # absent may have been cut rather than never written. A marker that
        # IS present was read inside the cut and scores normally.
        truncated = bool(cut) and any(c and c.lower() in ask.lower()
                                     for c in cut)
        if truncated and not states:
            events.append({"event": "turn_flag",
                           "reason": "the reply was cut at the print cap, so "
                                     "a missing marker is not evidence"})
        for st in states:
            events.append({"event": "lookup_route", "state": st,
                           "retrieved": ran})
        if LEGACY_CONSTANT in reply.lower():
            events.append({"event": "turn_flag",
                           "reason": "the deleted constant still appears in "
                                     "this reply"})
        credit = source_credit_without_a_lookup(reply, ran)
        if credit:
            events.append({"event": "turn_flag", "reason": credit})
        if asked_instead(reply):
            events.append({"event": "turn_ask_instead", "reason": "asked a "
                           "question instead of answering"})
        if _is_bubble(reply, bubbles):
            events.append({"event": "turn_flag",
                           "reason": "the reply is a progress bubble, not an "
                                     "answer"})
        why = marker_disagreement(states, ran, fetched)
        if why:
            events.append({"event": "turn_flag", "reason": why})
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
        (f"retrieval precision  {pct(res['retrieval_precision'])} "
         f"({res['retrievals_used']}/{res['retrieved_l']} used)")
        if res.get("states_recorded", True) else
        (f"retrieval precision  n/a - no reply in this run records a state, "
         f"so whether the {res['retrieved_l']} fetches were used has no "
         f"evidence either way"),
        f"false flag rate      {pct(res['false_flag_rate'])} "
        f"({res['false_flags']}/{res['sr_items']} S/R turns)",
    ]
    if res.get("asked_instead"):
        lines.append(f"asked instead        {res['asked_instead']} L turn(s) "
                     f"asked a question and stated no figure, so they are not "
                     f"silent assertions: "
                     + "; ".join((a or "")[:40] for a
                                 in res["asked_instead_items"][:3]))
    if res.get("disagreements"):
        lines.append(f"marker vs tool log  {res['disagreements']} turn(s) "
                     f"excluded, the record and the run disagree: "
                     + "; ".join(f"{(a or '')[:40]!r} ({w})"
                                 for a, w in res["disagreement_items"][:3]))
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
    ap.add_argument("--cut", default="",
                    help="comma-separated asks whose reply was truncated by "
                         "a print cap; a missing marker there is not evidence")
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
        bubbles = []
        if isinstance(data, dict):
            bubbles = list((data.get("meta") or {})
                           .get("progress_bubbles", {}).values())
            bubbles = [b for grp in bubbles
                       for b in (grp if isinstance(grp, list) else [grp])]
            data = data.get("turns") or data.get("rows") or data.get("items") \
                or []
        cut = [c for c in (a.cut or "").split(",") if c.strip()]
        events = events_from_replies(data, cut=cut, bubbles=bubbles)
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
