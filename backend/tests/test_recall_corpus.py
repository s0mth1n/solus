"""The recall decisions the suite actually makes, as data.

Harvested (main f081063e, 12-17) by wrapping Store.recall while the suite ran -
see tests/fixtures/recall_decisions.json, which carries the whole harvest: the
query, the memory store it was asked against (every live row and every retired
one, since bm25 is relative to the whole index), and the fact that came back
first. The instrument is a plugin, not this file, because the behaviour has to
be recorded while the real tests drive it rather than re-created here.

WHY THE STORE TRAVELS WITH THE QUERY. Ranking is a comparison. A fact only
"wins" against the candidates that were actually there, so each case replays
into a fresh store seeded with the rows that store held, in the order it held
them, and asks the same question with the same clock. Anything less would
measure a corpus of one row per question, which is green whatever the ranker
does.

WHAT IS NOT HERE. 263 calls were harvested. 38 returned nothing, 64 were asked
against a store of fewer than 2 or more than 30 facts (no choice to make, or a
store too big for this file), and 20 were answered from something other than a
memory row, or were answered from a row that a merge or a link rewrote. Of the
rest, 90 were distinct and 84 replay to the same top row. The 6 that do not
were adjudicated one by one (main 12-17) and every one is a gap in the
instrument, not a defect in recall:
  two were asked with a chat named ("what did I tell you on telegram about the
    flat") and the instrument did not record the chat a fact was said in, so
    the chat filter - a real part of recall - had nothing to filter on;
  two were recall(merge=False) calls made by recall_answer(full=True), and the
    instrument did not record the argument, so the replay merged the facts the
    harvest had served separately;
  one was made with RECALL_PIN_FULL_RECENCY turned off at runtime, which no
    row in the database shows, so the replay used the default;
  one needed the people table (the relation lane: "who is the shopkeeper"),
    which the instrument did not record.
They are dropped rather than kept with a looser assertion, because a case that
only passes when the check is weakened is not evidence about the ranker, and
they are not rewritten to pass either: the fix, if it is wanted, is to record
more of what really happened.

WHAT IT BITES, measured rather than assumed (main 12-17): breaking one rule at a
time and re-running the 84 - the instrument is a plugin, the counts are what
pytest reported.
  serve the search order, no fusion at all            3 of 84 lose their top row
  newest first, no relevance                         11
  recency flattened (half-life 1e12 days)             2
  source trust flattened                              0
  the conflict pass off                              11
  the numbered-set filter off                         2
  pinned rows no longer keep full recency             1

TWO GAPS THE PROFILE SHOWS, so nobody reads more into it than it holds. No case
turns on source trust: a change to _TRUST_WEIGHT has to be caught by its own
tests, this corpus will not see it. And 42 of the 84 are two-fact stores -
that is what the suite's usage actually looks like - so a change that only
misorders among five or more rows can pass here.
"""
import json
import pathlib

import pytest

from solus.store import Store

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "recall_decisions.json"
DOC = json.loads(FIXTURE.read_text())
CASES = DOC["cases"]


def _insert(st, f, superseded_by=None):
    """Raw insert, in harvest order: ids keep their relative order, and the
    write path - which would supersede a seeded row on its own - stays out of
    the way. The FTS row goes in by hand for the same reason."""
    cur = st.db.execute(
        "INSERT INTO memory (kind, status, text, ts, source, trust, pinned, "
        "superseded_by) VALUES (?,?,?,?,?,?,?,?)",
        (f.get("kind") or "fact", f.get("status") or "confirmed", f["text"],
         f.get("ts"), "chat", f.get("trust"), int(f.get("pinned") or 0),
         superseded_by))
    st.vault_fts_add("memory", str(cur.lastrowid), f["text"])


def _ask(st, case):
    for f in case["facts"]:
        _insert(st, f)
    for f in case.get("retired") or ():
        _insert(st, f, superseded_by=f.get("superseded_by") or -1)
    st.db.commit()
    kw = {}
    if case.get("now") is not None:
        kw["now"] = case["now"]
    if case.get("limit"):
        kw["limit"] = case["limit"]
    return [str(x) for x in st.recall(case["query"], **kw)]


@pytest.mark.parametrize("case", CASES,
                         ids=["%02d %s" % (i, c["query"][:40])
                              for i, c in enumerate(CASES)])
def test_the_fact_he_asked_for_comes_back_first(tmp_path, case):
    st = Store(str(tmp_path))
    try:
        got = _ask(st, case)
    finally:
        st.db.close()
    assert got, f"nothing came back for {case['query']!r}"
    assert got[0].startswith(case["expect"]) or case["expect"] in got[0], (
        f"asked {case['query']!r} against {len(case['facts'])} facts, wanted "
        f"{case['expect']!r} first, got {got[0]!r}")


def test_the_corpus_is_whole_and_every_case_is_a_real_choice():
    """A corpus that quietly loses cases stops being evidence."""
    assert len(CASES) == 84, len(CASES)
    keys = set()
    for case in CASES:
        assert case["query"].strip(), case
        texts = [f["text"] for f in case["facts"]]
        assert len(texts) >= 2, ("a store with one fact asks no question of "
                                 "the ranker: %r" % case["query"])
        assert len(texts) == len(set(texts)), case["query"]
        assert case["expect"] in texts, (
            "the expected fact is not one of the rows the store held: %r"
            % case["expect"])
        key = (case["query"], case["expect"], tuple(texts),
               tuple(f["text"] for f in case.get("retired") or ()))
        assert key not in keys, f"the same case twice: {case['query']!r}"
        keys.add(key)
