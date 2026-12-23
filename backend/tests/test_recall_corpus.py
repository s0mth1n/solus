"""The recall decisions the suite actually makes, as data.

Harvested (main f081063e, 12-17) by wrapping Store.recall while the suite ran -
see tests/fixtures/recall_decisions.json, which carries the whole harvest: the
call and its arguments, the memory store it was asked against, the people
table, the recall knobs as the store had them, and the fact that came back
first. The instrument is a plugin, not this file, because the behaviour has to
be recorded while the real tests drive it rather than re-created here.

WHY THE STORE TRAVELS WITH THE QUERY. Ranking is a comparison. A fact only
"wins" against the candidates that were actually there, so each case replays
into a fresh store seeded with the rows that store held, in the order it held
them, and asks the same question with the same clock. Anything less would
measure a corpus of one row per question, which is green whatever the ranker
does.

THE KNOBS ARE PART OF THE CALL, and this is the case that proves it. One of
these 94 was made with RECALL_PIN_FULL_RECENCY turned off on the instance by a
test that turns the knob off on purpose. The same store, the same two facts,
the same clock gives "passport number is Z1234567" first with the knob on and
"passport office is in pune" first with it off. Both orders are correct for
their call, and the knob leaves no row in the database. A replay that carries
only the rows therefore serves two contradictory answers for what looks like
one question and reads as a flaky corpus. That is why `knobs` is a field on a
case and not a footnote.

WHAT IS NOT HERE, and the arithmetic that says so (the counts in the fixture
are written by the builder, and the test below checks they produce the case
count): 263 calls were harvested. 38 returned nothing, 64 were asked against a
store of fewer than 2 or more than 30 facts (no choice to make, or a store too
big to sit in this file), 20 were answered from something other than a memory
row - a merged person line, a linked page, a semantic hit. 141 remained, 94
were distinct, and all 94 replay to the same top row.

ONE HARVESTED ANSWER WAS WRONG, AND IT IS CORRECTED RATHER THAN KEPT (12-19,
row 18): the harvest records what came back first, not what should have.
"when did i buy the laptop" recorded "the charger for the laptop arrived on
the 9th", because "buy" never met "bought" and the charger row was newer. The
ranking eval (evals/recall_ranking_queries.json, laptop-when) has always said
the answer is "I bought the laptop on the 3rd"; once recall searches the past
tense too (Store._respell) that is what comes first, so case 57's expect is
that row now. The other 93 are unchanged.

RETIRED ROWS ARE NOT CARRIED: no case in this file has one, because the field
is not in the format. The harvest records the retired rows - bm25 is relative
to the whole index and they are in it - and exactly one harvested call had one
("wifi password"). Seeding it changes no outcome, so the field was dropped
rather than shipped as a mechanism that never fires, and the check is now
vacuous rather than passing. If a future case does depend on a retired row the
harvest has it and the field comes back with a case that needs it. An earlier
version of this file implied the mechanism was load-bearing: the case that
looked like evidence for it was the passport one, and that was the knob below,
not the rows.

WHAT A CASE CARRIES IS NOT WHAT A CASE NEEDS. The format can carry four things
the first version could not - the chat a fact was said in, the arguments a call
was made with (merge, dated, chat_id), the people table, and the recall knobs -
and the data uses them unevenly. Measured by removing each and re-running the
case (numbers are positions in `cases`):
  merge=False in args        2 cases (41, 42)                  both change their
                                                               top row without it
  chat_id as an argument     5 cases (81, 82, 84, 85, 86)      4 change
  chat_id on a fact row      9 cases (3, 4, 5, 81-86)          6 change
                                                               (3, 4, 81, 84,
                                                               85, 86)
  people rows               11 cases (34-40, 46, 64, 65, 66)   1 changes (64,
                                                               the shopkeeper)
  a knob override            1 case (51, the passport)         1 changes
So the people table is carried by more cases than need it, and the knob is
carried by exactly the case that needs it. The six calls that did not replay
before the rebuild are the ones that needed these: two provenance, two
merge=False, one knob, one people table.

WHAT IT BITES, measured rather than assumed (main 12-17): breaking one rule at
a time and re-running the 94.
  serve the search order, no fusion at all           5 of 94 lose their top row
  newest first, no relevance                        12
  recency flattened (half-life 1e12 days)            4
  the conflict pass off                             11
  the numbered-set filter off                        2
  pinned rows no longer keep full recency            1
  source trust flattened                             0

TRUST IS NOT COVERED HERE, and this file must not be read as covering it.
Flattening _TRUST_WEIGHT to 1.0 leaves all 94 of these cases green, and it left
every neighbouring recall file green when that was measured (test_recall_rank
4 passed, test_recall_pin 9, test_recall_by_chat 5, test_recall_lane_share 6,
all under the mutation). The cases here that carry a mixed-trust store were
decided by something else. The rule is held by
tests/test_recall_trust_ranking.py instead, which fails two of its four cases
under the same mutation: two facts matching equally, one he told me and one a
worker wrote, and the trusted one has to win. That file is the one to change if
source trust changes; this corpus will not notice.
"""
import json
import pathlib

import pytest

from stick.store import Store

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "recall_decisions.json"
DOC = json.loads(FIXTURE.read_text())
CASES = DOC["cases"]
COUNTS = DOC["counts"]


def _insert(st, f):
    """Raw insert, in harvest order: ids keep their relative order, and the
    write path - which would supersede a seeded row on its own - stays out of
    the way. The FTS row goes in by hand for the same reason."""
    cur = st.db.execute(
        "INSERT INTO memory (kind, status, text, ts, source, trust, pinned, "
        "superseded_by, chat_id) VALUES (?,?,?,?,?,?,?,?,?)",
        (f.get("kind") or "fact", f.get("status") or "confirmed", f["text"],
         f.get("ts"), f.get("source"), f.get("trust"),
         int(f.get("pinned") or 0), None, f.get("chat_id")))
    st.vault_fts_add("memory", str(cur.lastrowid), f["text"])


def _ask(st, case):
    for f in case["facts"]:
        _insert(st, f)
    now = case["args"]["now"]
    for p in case.get("people") or ():
        st.db.execute(
            "INSERT INTO people (name, relation, notes, trust, source, "
            "last_spoke, merged_into, created, updated) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (p["name"], p.get("relation"), p.get("notes"), p.get("trust"),
             p.get("source"), p.get("last_spoke"), p.get("merged_into"),
             now, now))
    st.db.commit()
    # the knobs the call was made under, which no row can show
    for k, v in (case.get("knobs") or {}).items():
        setattr(st, k, v)
    a = case["args"]
    kw = {"now": a["now"], "dated": a.get("dated", True),
          "merge": a.get("merge", True)}
    if a.get("limit"):
        kw["limit"] = a["limit"]
    if a.get("chat_id"):
        kw["chat_id"] = a["chat_id"]
    return [str(x) for x in st.recall(a["query"], **kw)]


@pytest.mark.parametrize("case", CASES,
                         ids=["%02d %s" % (i, c["args"]["query"][:40])
                              for i, c in enumerate(CASES)])
def test_the_fact_he_asked_for_comes_back_first(tmp_path, case):
    st = Store(str(tmp_path))
    try:
        got = _ask(st, case)
    finally:
        st.db.close()
    assert got, f"nothing came back for {case['args']['query']!r}"
    assert got[0].startswith(case["expect"]) or case["expect"] in got[0], (
        f"asked {case['args']['query']!r} against {len(case['facts'])} facts, "
        f"wanted {case['expect']!r} first, got {got[0]!r}")


def test_the_stored_provenance_adds_up_to_the_stored_cases():
    """One harvest, one set of numbers, and they produce this file.

    The corpus is only auditable if the counts in it describe the cases in it:
    a fixture whose history says 84 while it holds 94 is a fixture nobody can
    check.
    """
    assert COUNTS["calls"] == (COUNTS["returned_nothing"]
                               + COUNTS["store_out_of_range"]
                               + COUNTS["not_a_memory_row"]
                               + COUNTS["candidates"]), COUNTS
    assert COUNTS["candidates"] >= COUNTS["distinct"], COUNTS
    assert COUNTS["distinct"] - COUNTS["did_not_replay"] == COUNTS["cases"], (
        COUNTS)
    assert COUNTS["cases"] == len(CASES), (COUNTS["cases"], len(CASES))
    assert len(DOC["did_not_replay"]) == COUNTS["did_not_replay"], DOC[
        "did_not_replay"]


def test_every_case_is_a_real_choice_with_its_own_inputs():
    keys = set()
    for case in CASES:
        a = case["args"]
        assert a["query"].strip(), case
        texts = [f["text"] for f in case["facts"]]
        assert len(texts) >= 2, ("a store with one fact asks no question of "
                                 "the ranker: %r" % a["query"])
        assert len(texts) == len(set(texts)), a["query"]
        assert case["expect"] in texts, (
            "the expected fact is not one of the rows the store held: %r"
            % case["expect"])
        assert a["now"], case
        key = (a["query"], case["expect"], tuple(texts),
               tuple(sorted(case.get("knobs") or {})), a.get("merge"),
               a.get("chat_id"))
        assert key not in keys, f"the same case twice: {a['query']!r}"
        keys.add(key)
