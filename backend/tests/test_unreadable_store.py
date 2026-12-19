"""A broken store must not read as an empty one.

Five readers used to turn a database error into an empty list, so a fact that
is stored came back as absent and the agent told him it did not know something
it holds. Each reader now raises StoreUnreadable for a broken store and still
answers [] for a schema this build does not have (an older store), and the two
answer surfaces say "I could not check" instead of "nothing there".
"""

import sqlite3

import pytest

from solus import tools
from solus.store import Store, StoreUnreadable


class Broken:
    """Make one query fail the way a corrupt store fails."""

    def __init__(self, store, match, err="database disk image is malformed"):
        self.store, self.match, self.err = store, match, err
        self._orig = store.db.execute

    def __enter__(self):
        def execute(sql, *a, **k):
            if self.match in sql:
                raise sqlite3.OperationalError(self.err)
            return self._orig(sql, *a, **k)
        self.store.db.execute = execute
        return self

    def __exit__(self, *exc):
        self.store.db.execute = self._orig


class Ctx:
    """The little a tool needs from a turn."""

    def __init__(self, store):
        self.store = store
        self.tentative_facts = []


def _store(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "my flight is at 6pm on sunday", source="chat")
    return st


def test_his_kept_for_good_facts_do_not_read_as_none(tmp_path):
    st = _store(tmp_path)
    with Broken(st, "AND pinned=1"):
        with pytest.raises(StoreUnreadable):
            st.pinned_facts()


def test_the_vault_index_does_not_read_as_an_empty_vault(tmp_path):
    st = _store(tmp_path)
    with Broken(st, "vault_fts MATCH"):
        with pytest.raises(StoreUnreadable):
            st.vault_fts_search("flight")


def test_what_a_fact_used_to_say_does_not_read_as_never_said(tmp_path):
    st = _store(tmp_path)
    with Broken(st, "superseded_by IS NOT NULL"):
        with pytest.raises(StoreUnreadable):
            st.fact_history("flight")


def test_the_facts_about_a_person_do_not_read_as_no_facts(tmp_path):
    st = _store(tmp_path)
    with Broken(st, "AND text LIKE ?"):
        with pytest.raises(StoreUnreadable):
            st._facts_about_person("Meera")


def test_the_people_table_does_not_read_as_no_people(tmp_path):
    st = _store(tmp_path)
    with Broken(st, "FROM people WHERE"):
        with pytest.raises(StoreUnreadable):
            st._relation_people(["shopkeeper"])


def test_an_older_store_is_not_a_broken_one(tmp_path):
    """No such table is a build that predates the feature: [] is the truth."""
    st = _store(tmp_path)
    with Broken(st, "AND pinned=1", err="no such table: memory"):
        assert st.pinned_facts() == []
    with Broken(st, "vault_fts MATCH", err="no such table: vault_fts"):
        assert st.vault_fts_search("flight") == []


def test_recall_says_it_could_not_check_rather_than_nothing(tmp_path):
    """The answer surface: a read that failed is not a fact that is absent."""
    st = _store(tmp_path)

    def boom(*a, **k):
        raise StoreUnreadable("his memory", sqlite3.OperationalError("malformed"))

    st.recall_answer = boom
    out = tools._recall({"query": "what time is my flight"}, Ctx(st), None)
    assert "could not check" in out
    assert "could not be read" in out
    assert "Nothing" not in out


def test_fact_history_says_it_could_not_check_rather_than_nothing(tmp_path):
    from solus import facthistory
    st = _store(tmp_path)
    orig = facthistory.chains

    def boom(*a, **k):
        raise StoreUnreadable("what this fact used to say",
                              sqlite3.OperationalError("malformed"))

    facthistory.chains = boom
    try:
        out = tools._fact_history({"topic": "flight"}, Ctx(st), None)
    finally:
        facthistory.chains = orig
    assert "could not check" in out
    assert "could not be read" in out


def test_a_working_store_still_answers(tmp_path):
    """The guard must not turn every answer into an apology."""
    st = _store(tmp_path)
    out = tools._recall({"query": "what time is my flight"}, Ctx(st), None)
    assert "could not check" not in out
    assert "6pm" in out
