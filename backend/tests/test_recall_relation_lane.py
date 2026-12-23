"""A relation that lives in the people table is still an answer.

THE DEFECT (this row). The dream pass writes a person's relation into the
people table (dream.py, people_upsert), and the memory text need not contain
that word: "Asha owns the corner shop" remembered, "shopkeeper" in her row.
recall searched memory only, so "who is the shopkeeper" returned nothing while
the store held the answer. Measured both states: with the relation in the
text, rank 1; with it only in the people row, nothing.

WHAT IT DOES NOW: when nothing else matched, the question's words are looked up
against the relation and notes of the people rows, the people they name are
reached, and their facts come back through _facts_about_person - the same join
the one-hop expansion uses, so a person's facts are fetched one way.

THE REFUSAL MATTERS AS MUCH AS THE HIT. A relation lane is the kind of feature
that starts returning everyone, which is the padding failure from the other
side. A question that names no relation pulls nobody in, and a question that
already has an answer is not given one from the people table.
"""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stick.store import Store  # noqa: E402
from test_core import make_cfg  # noqa: E402


@pytest.fixture()
def store(tmp_path):
    st = Store(make_cfg(tmp_path, []).data_dir)
    yield st
    st.close()


def _seed(store, now):
    store.remember("fact", "Asha owns the corner shop and she keeps the keys",
                   source="chat", trust="owner", ts=now - 4 * 86400)
    store.remember("fact", "my flat number is 302", source="chat",
                   trust="owner", ts=now - 30 * 86400)
    store.people_upsert("Asha", "shopkeeper", "owns the corner shop")
    store.db.commit()


def test_a_relation_that_lives_only_in_the_people_table_is_reached(store):
    now = time.time()
    _seed(store, now)
    explain: dict = {}
    lines = [str(x) for x in store.recall("who is the shopkeeper", now=now,
                                          explain=explain)]
    assert any("Asha" in line for line in lines), lines
    assert explain.get("relation_people") == ["Asha"], explain


def test_a_question_that_names_no_relation_pulls_no_people_in(store):
    """The refusal. The people row exists and the question is about something
    else entirely: the answer is the fact, and nobody is fetched."""
    now = time.time()
    _seed(store, now)
    explain: dict = {}
    lines = [str(x) for x in store.recall("what is my flat number", now=now,
                                          explain=explain)]
    assert lines and lines[0].startswith("my flat number is 302"), lines
    assert not [x for x in lines if "Asha" in x], lines
    assert "relation_people" not in explain, explain


def test_the_lane_does_not_fire_when_the_question_already_has_an_answer(store):
    now = time.time()
    _seed(store, now)
    # "shop" is in Asha's notes and in the fact, so the direct match answers it
    explain: dict = {}
    lines = [str(x) for x in store.recall("who owns the corner shop", now=now,
                                          explain=explain)]
    assert lines, lines
    assert "relation_people" not in explain, explain


def test_the_lane_and_the_expansion_fetch_a_persons_facts_the_same_way(
        store, monkeypatch):
    """One join, not two: the lane names the people, the expansion joins their
    other facts, and both go through _facts_about_person."""
    now = time.time()
    _seed(store, now)
    calls = []
    real = store._facts_about_person

    def spy(name, limit=4):
        calls.append(name)
        return real(name, limit)

    monkeypatch.setattr(store, "_facts_about_person", spy)
    store.recall("who is the shopkeeper", now=now)
    assert "Asha" in calls, calls
