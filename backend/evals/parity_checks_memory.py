"""PARITY checks for memory: recall (B3, C3, C11), forgetting (C7) and the
write door (K1, K2, K3).

Every check asserts on the observable result: the line the answer surface
hands back, the tool result the model was given, or the rows in the table
after the real write door ran. A check that only asserted a function exists
would be a green tick that cannot go red, which is the defect the register
exists to catch.
"""
import struct
import time
from unittest.mock import patch

from evals.behaviour import Door


def _rows(d):
    return [dict(r) for r in d.rows(
        "SELECT id, text, superseded_by, trust, status FROM memory"
        " ORDER BY id")]


def _live(d):
    return [r for r in _rows(d) if r["superseded_by"] is None]


# ---------------------------------------------------------------- B3

def _unit(n, dims=8):
    v = [0.0] * dims
    v[n] = 1.0
    return v


def _fake_semantic_lane(vectors):
    """The embedding model is a file on disk and sqlite-vec is a compiled
    extension, so the lane is driven with a deterministic double - the same
    seam tests/test_embed.py uses. Everything above it is the real merge."""
    from solus import embedding as embed
    from solus.store import Store

    def _available(data_dir=None):
        return True

    def _embed(texts, data_dir=None):
        if all(t in vectors for t in texts):
            return [vectors.get(t) for t in texts]
        return None

    def _vec_ready(self):
        return True

    def _vec_table(self):
        return True

    def _vec_candidates(self, packed, k):
        return self.db.execute(
            "SELECT v.id, v.emb FROM memory_vec v JOIN memory m ON"
            " m.id=v.id WHERE m.superseded_by IS NULL LIMIT ?", (k,)
        ).fetchall()

    def _vec_add(self, mid, text):
        v = vectors.get(text)
        if v is None:
            return
        self.db.execute("CREATE TABLE IF NOT EXISTS memory_vec (id INTEGER"
                        " PRIMARY KEY, emb BLOB)")
        self.db.execute("INSERT OR REPLACE INTO memory_vec(id, emb)"
                        " VALUES (?,?)",
                        (mid, struct.pack("<%df" % len(v), *v)))
        self.db.commit()

    return [
        patch.object(embed, "available", _available),
        patch.object(embed, "embed", _embed),
        patch.object(Store, "_vec_ready", _vec_ready),
        patch.object(Store, "_vec_table", _vec_table),
        patch.object(Store, "_vec_candidates", _vec_candidates),
        patch.object(Store, "_vec_add", _vec_add),
    ]


async def b3_semantic_recall_finds_a_paraphrase():
    """B3: semantic recall finds a paraphrase.

    "which venue did we pick" shares no word with "dinner at Malaka Spice on
    Tuesday", so the word index cannot find it; the meaning lane must, and a
    fact that is not about it must stay out.

    WHY NOT "where did we eat last week" (measured 12-19): the lexical bridge
    maps "eat" to "dinner", so that question is answered by the word lane and
    the check passed with the meaning lane switched off. "venue" and "pick"
    bridge to nothing, which is what leaves the meaning lane as the only
    possible finder.

    THE FACT IS OUTSIDE THE WEEK ON PURPOSE (12-19). A row stored today is
    inside "last week"'s window, so the dated lane would return it and the
    check would pass with the meaning lane switched off - measured: with
    _vec_recall replaced by a no-op it stayed green until the row moved out
    of the window. The question still names a week, so the dated lane runs;
    it just has nothing to return, and the paraphrase can only come from
    the meaning lane.
    """
    from contextlib import ExitStack
    dinner = _unit(0)
    near = [0.92, 0.39] + [0.0] * 6
    vectors = {"dinner at Malaka Spice on Tuesday": dinner,
               "which venue did we pick": near}
    with ExitStack() as stack:
        for p in _fake_semantic_lane(vectors):
            stack.enter_context(p)
        async with Door({"front": [{"content": "Malaka Spice."}],
                         "worker": []}) as d:
            st = d.app.store
            st.remember("fact", "dinner at Malaka Spice on Tuesday",
                        source="chat", trust="owner",
                        ts=time.time() - 40 * 86400)
            st.remember("fact", "prefers aisle seats on flights",
                        source="chat", trust="owner", ts=1_000_000)
            ex: dict = {}
            lines = st.recall("which venue did we pick", explain=ex)
            said = " ".join(lines)
            assert "Malaka Spice" in said, said
            assert "aisle" not in said, said
            # and it was the MEANING lane that found it: the dated lane has
            # nothing in the window, and the fallback for a question with no
            # content words is a different path (C11's). Measured: with
            # _vec_recall replaced by a no-op this flag is the assertion that
            # goes red, and the row count alone did not.
            assert ex.get("semantic") is True, ex


# ---------------------------------------------------------------- C3

async def c3_recall_works_in_the_turn_the_fact_is_stored():
    """C3: recall works in the same turn the fact is stored.

    The model writes a fact and then asks for it back inside one turn. The
    tool result it gets must carry the row it just wrote - a recall that
    only sees yesterday's writes would answer the second half of a thought
    from nothing.
    """
    script = {"front": [
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "the plumber comes on "
                                              "thursday at 9am"})]},
        {"tool_calls": [("recall", {"query": "plumber"})]},
        {"content": "The plumber comes Thursday at 9am."}],
        "worker": []}
    async with Door(script) as d:
        await d.say("remember the plumber comes thursday at 9am")
        results = [str(m.get("content", ""))
                   for r in d.srv.requests
                   for m in r.get("messages", [])
                   if m.get("role") == "tool"]
        assert results, "no tool result reached the model at all"
        assert any("plumber" in t.lower() and "thursday" in t.lower()
                   for t in results), results[-3:]


# ---------------------------------------------------------------- C7

async def c7_a_forgotten_fact_stays_forgotten():
    """C7: a forgotten fact stays forgotten.

    Forget clears the row, and it does not come back by itself: a derived
    mention of the forgotten fact is refused and a restart keeps it gone.
    An owner restatement is a different act (the ruling of 12-11: storing
    and lifting are separate), so it is not asserted against here.
    """
    from solus.store import Store
    script = {"front": [
        {"tool_calls": [("forget", {"query":
                                    "forget the dentist appointment"})]},
        {"content": "Forgotten."}],
        "worker": []}
    async with Door(script) as d:
        d.app.store.remember("fact", "the dentist appointment is on monday",
                             source="chat", trust="owner")
        assert d.app.store.recall("dentist"), "the fact was never there"
        await d.say("forget the dentist appointment")
        assert not d.app.store.recall("dentist"), "the row survived the forget"
        assert d.texts(), "he was told nothing"
        # a derived mention of it must be refused, not re-learned
        assert d.app.store.remember("fact", "dentist appointment moved to "
                                    "tuesday", source="dream",
                                    trust="agent") is None, (
            "a derived mention re-learned the forgotten fact")
        assert not d.app.store.recall("dentist"), (
            "the forgotten fact came back through a derived write")
        # and a restart keeps it forgotten
        again = Store(d.app.cfg.data_dir)
        assert not again.recall("dentist"), "a restart brought it back"
        again.db.close()


# ---------------------------------------------------------------- C11

async def c11_a_vague_time_reference_resolves():
    """C11: a vague time reference resolves.

    "what did i say last week" is a window, not a search word: it must bring
    back what was said inside that week and leave out what was said a month
    before. A reference with no content at all still has to land on the
    newest things rather than answer nothing.
    """
    now = time.time()
    async with Door({"front": [{"content": "Last week: the dentist."}],
                     "worker": []}) as d:
        st = d.app.store
        st.remember("fact", "dentist on friday", source="chat",
                    trust="owner", ts=now - 3 * 86400)
        st.remember("fact", "bought a sofa", source="chat",
                    trust="owner", ts=now - 40 * 86400)
        week = " ".join(st.recall_answer("what did i say last week"))
        assert "dentist" in week, week
        assert "sofa" not in week, week
        vague = " ".join(st.recall_answer("when is that thing again"))
        assert "dentist" in vague or "sofa" in vague, vague


# ---------------------------------------------------------------- K1..K3

async def _say_twice(d, first, second, mid=1):
    """Two turns, each asking the model to write one fact with the remember
    tool - the door every explicit save goes through."""
    d.app._front_script = None
    await d.say(first, mid=mid)
    await d.say(second, mid=mid + 1)


async def k1_a_reworded_fact_is_one_row():
    """K1: a reworded fact is one row.

    The same fact written with the copula and filler in a different place
    ("the gate code is 4417" / "gate code 4417") is one row, not two - the
    normalized value is what decides, not the sentence around it.
    """
    script = {"front": [
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "the gate code is 4417"})]},
        {"content": "Saved."},
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "gate code 4417"})]},
        {"content": "Saved."}],
        "worker": []}
    async with Door(script) as d:
        await d.say("remember the gate code is 4417", mid=1)
        await d.say("note gate code 4417", mid=2)
        live = _live(d)
        assert len(live) == 1, live
        assert "4417" in live[0]["text"], live


async def k2_a_reworded_repeat_is_not_stored_twice():
    """K2: a reworded repeat is not stored twice.

    The same fact said again in different case and spacing is the same fact:
    the row count does not move and no supersede history is invented for a
    repeat.
    """
    script = {"front": [
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "his plate is MH12QZ4417"})]},
        {"content": "Saved."},
        {"tool_calls": [("remember", {"kind": "fact",
                                      "text": "His plate is mh12qz4417"})]},
        {"content": "Saved."}],
        "worker": []}
    async with Door(script) as d:
        await d.say("remember his plate is MH12QZ4417", mid=1)
        await d.say("his plate is mh12qz4417", mid=2)
        rows = _rows(d)
        assert len(rows) == 1, rows
        assert "MH12QZ4417" in rows[0]["text"].upper(), rows


async def k3_one_message_cannot_make_two_rows():
    """K3: one message cannot make two rows.

    One message, two doors: the model's remember tool writes the fact, and a
    derived line for the same message writes it again in its own wording,
    both carrying the same source message id. One row comes out.

    WHAT ACTUALLY STOPS THE SECOND ROW, MEASURED 12-19, AND IT IS NOT THE
    GUARD THE ID NAMES. The same-message guard (source_message_id) is a
    second line behind two earlier rules: the loose-restatement rule (an
    undated restatement whose words overlap >= 0.8 is dropped) and the
    normalised-value scan. With the guard alone disabled the second row is
    still dropped; with either earlier rule alone disabled it is still
    dropped. So the guard has no reachable input on this tree and this check
    cannot be reddened by breaking it. What this check proves is the CLAIM -
    one message, one row - and it goes red when both earlier rules are
    broken together, which is the only mutation that makes the second row
    land. The guard's unreachability is reported, not papered over: if
    someone deletes it, nothing here or anywhere else would notice.
    """
    from solus.store import Store
    async with Door({"front": [{"content": "ok"}], "worker": []}) as d:
        st = Store(d.app.cfg.data_dir)
        st.remember("fact", "the car service is on saturday", source="chat",
                    trust="owner", source_message_id=7)
        st.remember("fact", "the car service is just on saturday",
                    source="tool", trust="agent", source_message_id=7)
        rows = [dict(r) for r in st.db.execute(
            "SELECT id, text FROM memory ORDER BY id")]
        assert rows, "neither door wrote the fact"
        assert len(rows) == 1, [r["text"] for r in rows]
        st.db.close()


CHECKS = {
    "B3": b3_semantic_recall_finds_a_paraphrase,
    "C3": c3_recall_works_in_the_turn_the_fact_is_stored,
    "C7": c7_a_forgotten_fact_stays_forgotten,
    "C11": c11_a_vague_time_reference_resolves,
    "K1": k1_a_reworded_fact_is_one_row,
    "K2": k2_a_reworded_repeat_is_not_stored_twice,
    "K3": k3_one_message_cannot_make_two_rows,
}
