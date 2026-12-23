"""A correction in HIS words, not the old fact's words.

THE DEFECT (this row). recall("what is my flat number") served "my flat number
is 302" and "I moved to flat 405" as two facts, the old one first, because the
conflict pass could not see that they are one subject: they share one word,
neither entity contains the other, and a bare integer never becomes a value, so
the entity keeps it and no key matches. The result was a correction in
different words losing to the value it replaced.

WHAT PAIRS NOW, and only this: a statement "... is V1" with a mention where one
of the statement's own subject words is immediately followed by a different
value of the same kind ("flat 405"), and a statement with an explicit change
verb whose value after "to" differs ("I changed the gate code to 4418").

WHAT MUST NOT PAIR is the reason the rule is narrow, and each refusal has its
own test: two mentions with no copula, a different predicate, and two numbers
that merely sit in the same conversation.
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


def _add(store, text: str, days: int, now: float) -> int:
    rid = store.remember("fact", text, source="chat", trust="owner",
                         ts=now - days * 86400)
    store.db.commit()
    return rid


def _lines(store, query: str, now: float) -> list:
    return [str(x) for x in store.recall(query, now=now)]


def test_a_mention_of_the_same_thing_replaces_the_stated_value(store):
    now = time.time()
    _add(store, "my flat number is 302", 50, now)
    _add(store, "I moved to flat 405", 3, now)
    lines = _lines(store, "what is my flat number", now)
    assert lines, lines
    assert lines[0].startswith("I moved to flat 405"), lines
    assert not [x for x in lines if "302" in x], lines
    assert "replaced the other value" in lines[0], lines[0]


def _both_live(store, old_id: int) -> None:
    """Make a superseded row live AND searchable again.

    The write path supersedes an explicit correction as it stores it, and takes
    the old row out of vault_fts with it - so the conflict pass never sees that
    pair in the product. The read-side pass exists for the case where the write
    path did not: an import, a passive writer, a row restored from a backup.
    That state has to be built here, or the test passes on the write path and
    says nothing about the pass it names."""
    store.db.execute("UPDATE memory SET superseded_by=NULL WHERE id=?",
                     (old_id,))
    row = store.db.execute("SELECT text FROM memory WHERE id=?",
                           (old_id,)).fetchone()
    store.db.execute("INSERT INTO vault_fts(source, ref, text) "
                     "VALUES ('memory', ?, ?)", (str(old_id), row[0]))
    store.db.commit()


def test_an_explicit_change_is_recognised_by_the_write_path(store):
    """The strongest correction signal there is: a change verb with the new
    value after "to". It is already handled as the fact is stored."""
    now = time.time()
    old = _add(store, "the gate code is 4417", 40, now)
    _add(store, "I changed the gate code to 4418", 2, now)
    assert store.db.execute("SELECT superseded_by FROM memory WHERE id=?",
                            (old,)).fetchone()[0] is not None
    lines = _lines(store, "what is the gate code", now)
    assert lines and lines[0].startswith("I changed the gate code to 4418"), \
        lines


def test_an_explicit_change_pairs_when_the_write_path_did_not_supersede(store):
    """The read-side half: when both rows are live, the conflict pass has to
    see the same correction the write path would have, and the newer value has
    to win."""
    now = time.time()
    old = _add(store, "the gate code is 4417", 40, now)
    _add(store, "I changed the gate code to 4418", 2, now)
    _both_live(store, old)
    rows = store.db.execute("SELECT id, text, ts, trust, status FROM memory "
                            "WHERE superseded_by IS NULL").fetchall()
    got = store._conflicts(rows)
    assert got, "the two values were not paired"
    win, lose, _why = next(iter(got.values()))
    assert win["text"] == "I changed the gate code to 4418", (win["text"],
                                                             lose["text"])
    lines = _lines(store, "what is the gate code", now)
    assert lines and lines[0].startswith("I changed the gate code to 4418"), \
        lines
    assert not [x for x in lines if "4417" in x], lines


def test_two_mentions_are_not_a_correction(store):
    """No copula on either side: "file 39" and "file 40" are two files, not one
    file whose number changed."""
    now = time.time()
    _add(store, "file 39 is the draft", 20, now)
    _add(store, "file 40 is the final", 2, now)
    lines = _lines(store, "which file is the final", now)
    assert [x for x in lines if "file 40" in x], lines
    assert [x for x in lines if "file 39" in x], lines
    assert not [x for x in lines if "replaced the other value" in x], lines


def test_a_different_predicate_is_not_a_correction(store):
    """"the flat costs 12000" says something else about the flat: the number
    follows "costs", not the subject word, so it is not the flat's number."""
    now = time.time()
    _add(store, "my flat number is 302", 50, now)
    _add(store, "the flat costs 12000 a month", 2, now)
    lines = _lines(store, "what is my flat number", now)
    assert [x for x in lines if "302" in x], lines
    assert [x for x in lines if "12000" in x], lines
    assert not [x for x in lines if "replaced the other value" in x], lines


def test_numbers_in_unrelated_sentences_are_not_a_correction(store):
    now = time.time()
    _add(store, "my room number is 12", 30, now)
    _add(store, "the gate code is 4418", 1, now)
    lines = _lines(store, "what is my room number", now)
    assert [x for x in lines if "12" in x], lines
    assert not [x for x in lines if "replaced the other value" in x], lines
