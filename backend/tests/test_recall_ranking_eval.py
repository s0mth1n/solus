"""The ranking eval is a measurement too, so what is tested is the ruler.

The set's promise is structural: every question has at least two rows that
could answer it, which is what makes it able to say anything about the
weights. That is asserted here, because a question that quietly stops
competing turns this back into the first set. The ordering functions are
pinned the same way: each one has to pick the row its name says it picks.
No hit rate is asserted - this pass measures, it does not gate.
"""
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from evals import recall_ranking as rr  # noqa: E402

SPEC = rr.load_set()


@pytest.fixture(scope="module")
def run():
    """The scored rows, and every fact that showed up as a candidate. One
    store, so the assertions below are about the same measurement."""
    facts = {f["id"]: f for f in SPEC["facts"]}
    store, now = rr.build_store(SPEC)
    try:
        rows = rr.score(store, SPEC, now)
        seen = set()
        for case in SPEC["cases"]:
            explain: dict = {}
            store.recall(case["query"], now=now, explain=explain)
            for cand in explain.get("scored") or []:
                seen.add(rr._which(str(cand["row"]["text"]), facts))
        return rows, seen
    finally:
        store.close()


def test_every_question_points_at_a_fact_that_is_there():
    facts = {f["id"] for f in SPEC["facts"]}
    assert [c["id"] for c in SPEC["cases"]
            if not rr._expected(c).issubset(facts)] == []


def test_no_fact_is_dead_weight(run):
    """In THIS set a fact is either the answer to a question or one of the
    rows competing for it - that is the difference from the first set. A fact
    that is neither is a fixture that measures nothing."""
    rows, seen = run
    used = {e for c in SPEC["cases"] for e in rr._expected(c)}
    facts = {f["id"] for f in SPEC["facts"]}
    assert facts <= used | seen, facts - used - seen


def test_the_set_has_no_duplicate_ids_or_questions():
    ids = [c["id"] for c in SPEC["cases"]]
    assert len(ids) == len(set(ids))
    queries = [c["query"] for c in SPEC["cases"]]
    assert len(queries) == len(set(queries))


def test_the_four_kinds_of_competition_are_all_present():
    shapes = {c["shape"] for c in SPEC["cases"]}
    need = {"two facts one person", "correction both values", "near miss",
            "old fact vs new fact", "refusal"}
    assert need <= shapes, need - shapes
    assert shapes <= set(SPEC["shapes"]), shapes - set(SPEC["shapes"])


def test_every_question_has_something_competing(run):
    """THE POINT OF THIS SET, and the reason it is not the first one: a
    question with one candidate cannot measure a weighting. Measured on the
    real store, not asserted from the fixture's shape."""
    rows, _seen = run
    thin = {r["id"]: r["candidates"] for r in rows if r["candidates"] < 2}
    assert thin == {}, f"questions with nothing competing: {thin}"


def _cand(rel, rec, tw, score, cid, text):
    return {"rel": rel, "rec": rec, "tw": tw, "score": score, "id": cid,
            "row": {"text": text}}


CANDS = [
    _cand(rel=0.5, rec=0.9, tw=1.0, score=0.62, cid=1, text="newer weaker"),
    _cand(rel=1.0, rec=0.1, tw=1.0, score=0.73, cid=2, text="older better"),
    _cand(rel=0.8, rec=0.5, tw=0.6, score=0.67, cid=3, text="middle"),
]


def test_each_ordering_picks_the_row_its_name_says():
    assert rr.order(CANDS, "as ranked now")[0]["id"] == 2      # highest score
    assert rr.order(CANDS, "relevance-first")[0]["id"] == 2    # highest rel
    assert rr.order(CANDS, "recency-first")[0]["id"] == 1      # highest rec
    # and the order is total: every candidate appears once
    for how in rr.ORDERINGS:
        assert sorted(c["id"] for c in rr.order(CANDS, how)) == [1, 2, 3]


def test_the_orderings_disagree_where_the_weights_disagree():
    """The two counterfactuals are not the same ordering as the one in use:
    if they were, the comparison would be measuring nothing."""
    now_top = rr.order(CANDS, "as ranked now")[0]["id"]
    assert rr.order(CANDS, "relevance-first")[0]["id"] == now_top
    assert rr.order(CANDS, "recency-first")[0]["id"] != now_top


class _OneLine:
    """A store whose recall returns one candidate, to check the scoring."""

    def __init__(self, cand):
        self.cand = cand

    def recall(self, query, now=None, explain=None, **_kw):
        if explain is not None:
            explain["scored"] = [self.cand]
        return [str(self.cand["row"]["text"])]

    def close(self):
        pass


def test_the_score_counts_a_hit_only_when_the_answer_is_first():
    fact = next(f for f in SPEC["facts"] if f["id"] == "f-appt")
    spec = {"facts": SPEC["facts"],
            "cases": [{"id": "appointment-when", "query": "when is my dentist "
                       "appointment", "expect": "f-appt"}]}
    hit = _OneLine(_cand(1.0, 1.0, 1.0, 1.0, 1, fact["text"]))
    rows = rr.score(hit, spec, now=0.0)
    assert rows[0]["answers"]["as ranked now"]["hit@1"] is True, rows
    miss = _OneLine(_cand(1.0, 1.0, 1.0, 1.0, 1, "a line about something else"))
    rows = rr.score(miss, spec, now=0.0)
    assert rows[0]["answers"]["as ranked now"]["hit@1"] is False, rows
    assert rows[0]["answers"]["as ranked now"]["hit@3"] is False, rows
