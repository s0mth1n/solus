"""The recall eval is a measurement, so what is tested here is the ruler.

Not the score: a question that misses stays in the set and the number is
reported, which is the whole point of a baseline. What these tests hold is
that the set cannot rot (a question pointing at a fact that is not there, a
duplicate id, a shape quietly dropped) and that the harness can actually
detect a broken recall - a stub that returns nothing, or returns the wrong
line, has to move the numbers. A measurement nobody has seen fail is not a
measurement.
"""
import json
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from evals import recall as ev  # noqa: E402

SPEC = ev.load_set()


def _ids(rows):
    return [r["id"] for r in rows]


def test_every_question_points_at_a_fact_that_is_there():
    facts = {f["id"] for f in SPEC["facts"]}
    assert [c["id"] for c in SPEC["cases"]
            if not ev._expected(c).issubset(facts)] == []
    # and a control is a question with NO answer in the fixture, on purpose
    assert all(not c.get("expect") for c in SPEC["controls"]), SPEC["controls"]


def test_the_set_has_no_duplicate_ids_or_questions():
    everything = list(SPEC["cases"]) + list(SPEC["controls"])
    assert len(_ids(everything)) == len(set(_ids(everything)))
    queries = [c["query"] for c in everything]
    assert len(queries) == len(set(queries)), queries
    assert all(q.strip() for q in queries)
    # every fact is either the answer to a question or marked as context (a
    # distractor the store holds on purpose): a fact that is neither is dead
    # weight, and a distractor that is not marked would look like one
    used = {e for c in SPEC["cases"] for e in ev._expected(c)}
    context = {f["id"] for f in SPEC["facts"] if f.get("context")}
    facts = {f["id"] for f in SPEC["facts"]}
    assert facts <= used | context, facts - used - context
    assert not (used & context), used & context


def test_the_shapes_he_actually_asks_in_are_all_covered():
    """A set that loses its hard shapes stops measuring anything: the
    expansion, the bridge, the typo, the correction and the control are the
    ones a change to recall can quietly break."""
    shapes = {c["shape"] for c in list(SPEC["cases"]) + list(SPEC["controls"])}
    need = {"person+place", "person+role", "event+date", "preference",
            "deadline", "project", "device", "numbered set", "correction",
            "two facts one person", "bridge", "typo", "no shared word",
            "control"}
    assert need <= shapes, need - shapes
    assert shapes <= set(SPEC["shapes"]), shapes - set(SPEC["shapes"])


def test_the_set_cannot_quietly_shrink():
    """A failing question stays. If a count here has to change, the change is
    visible in the diff and has to be argued for."""
    assert len(SPEC["cases"]) >= 18, len(SPEC["cases"])
    assert len(SPEC["controls"]) >= 3, len(SPEC["controls"])
    assert len(SPEC["facts"]) >= 18, len(SPEC["facts"])


class _Stub:
    """A store whose recall answers however the test tells it to."""

    def __init__(self, lines):
        self.lines = lines

    def recall(self, query, now=None, **_kw):
        return list(self.lines)

    def close(self):
        pass


def test_the_harness_counts_nothing_when_recall_returns_nothing():
    rows = ev.score(_Stub([]), SPEC, now=0.0)
    m = ev.metrics(rows)
    assert m["hit@5"] == 0 and m["hit@3"] == 0 and m["hit@1"] == 0, m
    assert m["silent"] == m["questions"], m
    assert m["padding_lines"] == 0, m


def test_the_harness_counts_padding_when_recall_returns_a_wrong_line():
    """A line that shares no word with the question is padding. One that
    shares a word is a near miss, not padding - so the count is every
    question whose words do not meet the line's."""
    stub = "a line about something else entirely"
    rows = ev.score(_Stub([stub]), SPEC, now=0.0)
    m = ev.metrics(rows)
    assert m["hit@5"] == 0, m
    everything = list(SPEC["cases"]) + list(SPEC["controls"])
    disjoint = [c["id"] for c in everything
                if not (ev._words(c["query"]) & ev._words(stub))]
    assert m["padding_questions"] == len(disjoint), (
        m["padding_questions"], len(disjoint))
    assert m["invented"] == m["controls"], m


def test_the_harness_puts_a_hit_at_the_position_recall_gave_it():
    fact = next(f for f in SPEC["facts"] if f["id"] == "f-flight")
    rows = ev.score(_Stub(["a line about something else entirely",
                           fact["text"] + " [2026-12-01]"]), SPEC, now=0.0)
    got = {r["id"]: r for r in rows}["flight-when"]
    assert got["pos"] == 2, got
    m = ev.metrics(rows)
    assert m["hit@1"] == 0 and m["hit@3"] >= 1, m
    # the wrong line came first, so it is counted as padding, not as a hit
    assert got["padding"] == ["a line about something else entirely"], got


def test_the_harness_scores_a_correction_at_the_value_he_holds_now():
    """The newer of two live values is the answer: a hit on the retired one
    is not a hit, and the harness has to say so."""
    rows = ev.score(_Stub(["the gate code is 4417 [2026-11-27]"]), SPEC,
                    now=0.0)
    got = {r["id"]: r for r in rows}["gate-code"]
    assert got["pos"] is None, got


def test_the_recorded_baseline_describes_this_set():
    """The numbers are recorded so tomorrow's run has something to move
    against. They are not asserted: this test holds the file's shape and that
    it covers every question, not that the score is good."""
    path = ev.BASELINE_PATH
    if not os.path.exists(path):
        pytest.skip("no baseline recorded yet: run python3 -m evals.recall "
                    "--write-baseline")
    with open(path, encoding="utf-8") as fh:
        was = json.load(fh)
    for key in ("hit@1", "hit@3", "hit@5", "silent", "padding_questions",
                "padding_lines", "invented", "questions", "controls"):
        assert key in was["metrics"], (key, was["metrics"].keys())
    ids = {r["id"] for r in list(SPEC["cases"]) + list(SPEC["controls"])}
    assert ids <= set(was["ranks"]), ids - set(was["ranks"])
    assert was["metrics"]["questions"] == len(SPEC["cases"])
