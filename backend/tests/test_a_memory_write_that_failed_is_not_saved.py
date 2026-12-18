"""A memory write that failed is never answered as if it landed (12-19).

Live 12-19: the day composer assigned _cue_same on only one of its two
branches, so the other raised UnboundLocalError after the new row was
committed. The row was stored, the row it replaced stayed live, and the
sentence he read was "Something broke on my side" - the app telling him a
thing happened when it did not, in the one place where the only question he
has is "is it stored".

The store now reports which shape a failed write is (solus/store.py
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


def test_a_new_row_whose_old_row_did_not_retire_says_both_are_live():
    """THE SHAPE THAT BIT HIM (12-19). The composer retires the row it
    replaces after its own row is committed, so a raise there leaves two
    facts that both read as true. He is told that, and asked which stands -
    he is not told "something broke" over a store holding both."""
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
            assert "both read as true" in said, said
            assert "Something broke" not in said, said
            rows = _live(d)
            assert len(rows) == 2, rows

    asyncio.run(go())
