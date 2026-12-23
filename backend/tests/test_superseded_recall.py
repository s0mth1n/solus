"""Superseded-fact recall: the newest statement about a subject is the one
Stick answers with, an older value stays available for a history question,
and a correction lands whatever words carry it.

The headline gap (verifier, 12-13): "mom's flight is now 9pm" after an
earlier "6pm" still answered 6pm. These pin the class, not the sentence.
"""
import asyncio
import time

import pytest

from test_core import make_app, run
from stick.store import Store


def live(st):
    return [r["text"] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL ORDER BY id")]


def all_rows(st):
    return [(r["id"], r["text"], r["superseded_by"]) for r in st.db.execute(
        "SELECT id, text, superseded_by FROM memory ORDER BY id")]


# ---- 1. a fact corrected in the same conversation ----------------------

def test_a_correction_in_the_same_conversation_wins(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "mom's flight is 9pm", source="chat", trust="owner")
    assert live(st) == ["mom's flight is 9pm"], all_rows(st)
    assert "6pm" not in " ".join(st.recall("when is mom's flight"))


def test_a_corrected_fact_is_kept_as_history_not_deleted(tmp_path):
    st = Store(str(tmp_path))
    old = st.remember("fact", "mom's flight is at 6pm",
                      source="chat", trust="owner")
    new = st.remember("fact", "mom's flight is 9pm",
                      source="chat", trust="owner")
    row = st.db.execute("SELECT superseded_by, valid_to FROM memory "
                        "WHERE id=?", (old,)).fetchone()
    assert row["superseded_by"] == new
    assert row["valid_to"]


# ---- 2. a fact corrected days later -----------------------------------

def test_a_correction_days_later_wins(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat",
                trust="owner", ts=time.time() - 6 * 86400)
    st.remember("fact", "mom's flight is 9pm", source="chat", trust="owner")
    assert live(st) == ["mom's flight is 9pm"], all_rows(st)


def test_a_correction_days_later_with_a_cue_wins(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "the plumber costs 1800", source="chat",
                trust="owner", ts=time.time() - 40 * 86400)
    st.remember("fact", "actually the plumber costs 2200",
                source="chat", trust="owner")
    assert len(live(st)) == 1, all_rows(st)
    assert "2200" in live(st)[0]


# ---- 3. a correction in any form --------------------------------------

@pytest.mark.parametrize("said", [
    "mom's flight is 9pm",
    "mom's flight is now 9pm",
    "no, mom's flight is 9pm",
    "actually mom's flight is 9pm",
    "make that 9pm for mom's flight",
    "sorry, mom's flight is 9pm instead",
    "mom's flight moved to 9pm",
])
def test_a_correction_lands_whatever_words_carry_it(tmp_path, said):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", said, source="chat", trust="owner")
    assert len(live(st)) == 1, all_rows(st)
    assert "9pm" in live(st)[0]


# ---- 4. two people with similar facts --------------------------------

def test_two_people_with_similar_facts_stay_two(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "dad's flight is at 9pm", source="chat", trust="owner")
    assert len(live(st)) == 2, all_rows(st)


def test_a_correction_about_one_person_leaves_the_other_alone(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "dad's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "mom's flight is 9pm", source="chat", trust="owner")
    assert sorted(live(st)) == ["dad's flight is at 6pm",
                               "mom's flight is 9pm"], all_rows(st)


def test_two_different_identifiers_stay_two(tmp_path):
    # a number in identifier position names which invoice, it is not a
    # changed value: "invoice 1042" and "invoice 1043" are two facts
    st = Store(str(tmp_path))
    st.remember("fact", "invoice 1042 is due friday", source="chat",
                trust="owner")
    st.remember("fact", "invoice 1043 is due friday", source="chat",
                trust="owner")
    assert len(live(st)) == 2, all_rows(st)


# ---- 5. a fact nothing supersedes is recalled as it stands ------------

def test_a_fact_nothing_supersedes_is_recalled(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "the boiler service is on 3 jan", source="chat",
                trust="owner")
    hits = st.recall("when is the boiler service")
    assert hits and "3 jan" in hits[0], hits


def test_an_unrelated_fact_does_not_retire_it(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "the boiler service is on 3 jan",
                source="chat", trust="owner")
    assert len(live(st)) == 2, all_rows(st)
    assert "6pm" in " ".join(st.recall("when is mom's flight"))


# ---- 6. the answer depends on the newest fact ------------------------

def test_the_front_prompt_carries_only_the_newest_value(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "9pm."}]})
    st = app.store
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "no, mom's flight is 9pm",
                source="chat", trust="owner")

    async def go():
        await app.handle({"text": "when is mom's flight?", "message_id": 7})
    run(asyncio.wait_for(go(), timeout=30))
    prompt = "\n".join(str((r.get("messages") or [{}])[0].get("content", ""))
                       for r in srv.requests)
    srv.stop()
    assert "9pm" in prompt
    assert "6pm" not in prompt


def test_a_superseded_row_is_not_in_the_current_memory_block(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "mom's flight is 9pm", source="chat", trust="owner")
    dump = "\n".join(st.memory_dump(20))
    assert "9pm" in dump
    assert "6pm" not in dump


# ---- 7. older values answer a history question -----------------------

def test_an_older_value_answers_a_history_question(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "mom's flight is 9pm", source="chat", trust="owner")
    hits = " ".join(st.recall("what was mom's flight time before?"))
    assert "9pm" in hits          # the current value is still there
    assert "6pm" in hits          # and the earlier one is reachable
    assert "earlier" in hits.lower() or "until" in hits.lower()


def test_a_current_question_does_not_carry_the_old_value(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "mom's flight is 9pm", source="chat", trust="owner")
    hits = " ".join(st.recall("when is mom's flight"))
    assert "9pm" in hits
    assert "6pm" not in hits


# ---- 8. the read side, when two rows for one subject are live --------

def test_two_live_rows_for_one_subject_read_as_one_current_value(tmp_path):
    # a store written before this fix, or by a path that missed the
    # supersede: the read side still has to answer with the newer value
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "mom's flight is 9pm", source="chat", trust="owner")
    st.db.execute("UPDATE memory SET superseded_by=NULL, valid_to=NULL")
    st.db.commit()
    for r in st.db.execute("SELECT id, text FROM memory").fetchall():
        st.vault_fts_add("memory", str(r["id"]), r["text"])
    hits = st.recall("when is mom's flight")
    # ONE VALUE, NOT TWO (solus/recall-conflict): the read side answers with
    # the value he holds and names the other by its date, instead of handing
    # back both rows with one of them marked as an earlier value
    assert len(hits) == 1, hits
    assert hits[0].startswith("mom's flight is 9pm"), hits
    assert "replaced the other value he has, from" in hits[0], hits
    assert "6pm" not in hits[0], hits


# ---- 9. the history question reaches the model -----------------------

def test_the_history_question_reaches_the_model_with_the_old_value(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "9pm."},
                                             {"content": "It was 6pm."}]})
    st = app.store
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    st.remember("fact", "no, mom's flight is 9pm",
                source="chat", trust="owner")

    async def go():
        await app.handle({"text": "when is mom's flight?", "message_id": 1})
        await app.handle({"text": "what was mom's flight time before?",
                          "message_id": 2})
    run(asyncio.wait_for(go(), timeout=30))
    prompts = [str((r.get("messages") or [{}])[0].get("content", ""))
               for r in srv.requests]
    srv.stop()
    assert len(prompts) == 2, prompts          # the second turn reached it
    block = prompts[1].split("Memory you hold right now:")[-1]
    assert "9pm" in block
    assert "6pm" in block and "earlier value" in block


def test_a_flight_search_with_no_city_still_asks_for_it(tmp_path):
    from stick.agent import _flight_ask_no_origin
    st = Store(str(tmp_path))
    st.remember("fact", "mom's flight is at 6pm", source="chat", trust="owner")
    # a search still gets the guard: nothing he told us answers it
    assert _flight_ask_no_origin("what is the cheapest flight to delhi", st)
    assert _flight_ask_no_origin("book me a flight", st)
    assert _flight_ask_no_origin("flights to delhi tomorrow?", st)
    # a question about the fact he told us does not
    assert not _flight_ask_no_origin("what was mom's flight time before?", st)
    assert not _flight_ask_no_origin("what time does mom's flight land?", st)
