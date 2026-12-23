"""A memory write that failed is never answered as if it landed (12-19).

Live 12-19: the day composer assigned _cue_same on only one of its two
branches, so the other raised UnboundLocalError after the new row was
committed. The row was stored, the row it replaced stayed live, and the
sentence he read was "Something broke on my side" - the app telling him a
thing happened when it did not, in the one place where the only question he
has is "is it stored".

The store now reports which shape a failed write is (stick/store.py
MemoryWriteFailed):

  - saved=False - nothing landed, so the reply says the fact is not in memory;
  - saved=True - the new row is committed and the old one is still live, so
    the reply says both read as true and asks which stands.

Both are tested through the real front door, because the swallow that made
this invisible sits between the store and the reply.
"""
import asyncio

from evals.behaviour import Door


def _live(d):
    return [r["text"] for r in d.rows(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]


class _NoFts:
    """The store's connection, with the index write failing and everything
    else intact: the row insert succeeds and the fts insert does not."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, *a):
        return self._real.__exit__(*a)

    def execute(self, sql, *a):
        if "INSERT INTO memory_fts" in sql:
            raise RuntimeError("database is locked")
        return self._real.execute(sql, *a)


def test_a_row_that_cannot_be_indexed_lands_nowhere():
    """HALF A ROW IS NOT A ROW (12-19). The insert and its index entry are
    one write: a row stored and unfindable is worse than a write refused, and
    the open transaction would have landed it on the next commit anyway."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            real = d.app.store.db
            d.app.store.db = _NoFts(real)
            try:
                await d.say("the shoot is on friday")
            finally:
                d.app.store.db = real
            said = (d.last() or "")
            assert "not in memory" in said, said
            assert "Something broke" not in said, said
            assert _live(d) == [], _live(d)

    asyncio.run(go())


def test_a_failed_retire_takes_the_new_row_with_it():
    """THE SHAPE INTEGRATION FOUND (12-19). The composer inserts its row and
    then retires the rows that row replaces, with a read and a decision in
    between. One transaction holds the pair, so a retire that raises takes the
    new row with it: he is told the fact is not in memory, and the store holds
    the one fact it held before - never two that both read as true."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is on friday")
            assert len(_live(d)) == 1, _live(d)

            def refuse(*a, **kw):
                raise RuntimeError("database is locked")

            d.app.store.supersede = refuse
            await d.say("the shoot is on monday")
            said = (d.last() or "")
            assert "not in memory" in said, said
            assert "Something broke" not in said, said
            rows = _live(d)
            assert len(rows) == 1, rows
            assert "friday" in rows[0].lower(), rows

    asyncio.run(go())


def test_a_candidate_that_moved_is_not_retired():
    """THE DECISION IS MADE BEFORE AN AWAIT (12-19). A transaction cannot be
    held across a model call, so the light-model path decides optimistically
    and re-checks at write time: a row that is no longer the text the model
    was shown is left alone. Retiring it would delete a fact nobody decided
    about, quietly."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is on friday")
            live = d.rows("SELECT id, text FROM memory WHERE superseded_by "
                          "IS NULL")
            assert len(live) == 1, live
            old = live[0]
            new_id = d.app.store.remember(
                "fact", "the shoot is on Monday 21 Dec 2026", source="chat")
            kept = d.app._retire_decided(
                {"id": old["id"], "text": "the shoot is on thursday"},
                new_id)
            assert kept is False, "a row the model never saw was retired"
            rows = _live(d)
            assert any("friday" in t.lower() for t in rows), rows

    asyncio.run(go())


def test_a_derived_index_that_fails_does_not_report_a_stored_fact_as_lost():
    """THE OPPOSITE LIE (12-19). The row is committed, then the vault index
    and the vector index are written. A raise from either used to reach the
    reply, so he was told the fact was not in memory while it sat in the
    store - which teaches him not to trust a store that is working. The
    indexes are derived: traced, never raised."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            def refuse(kind, *a, **kw):
                if kind == "memory":        # the message write is not ours
                    raise RuntimeError("fts is gone")

            d.app.store.vault_fts_add = refuse
            d.app.store._vec_add = lambda mid, text: refuse("memory")
            d.app.store.action_log = refuse
            await d.say("the shoot is on friday")
            said = (d.last() or "")
            assert "not in memory" not in said, said
            assert "Something broke" not in said, said
            assert len(_live(d)) == 1, _live(d)

    asyncio.run(go())


def test_a_delete_commits_when_its_index_delete_fails():
    """A delete whose index delete raised left the transaction open, and the
    next commit landed the delete with the index entry still there: search
    returned a fact that was gone. The delete is the write; the index is
    derived."""
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is on friday")
            mid = d.rows("SELECT id FROM memory WHERE superseded_by IS NULL"
                         )[0]["id"]

            def refuse(*a, **kw):
                raise RuntimeError("fts is gone")

            d.app.store.vault_fts_del = refuse
            assert d.app.store.memory_delete(mid) is True
            assert _live(d) == [], _live(d)

    asyncio.run(go())
