"""A correction with nothing to correct is not a memory change.

Live 12-15: he asked for the history of rivers in the indian subcontinent, then
said "actually i meant the rivers of europe, not india". The memory prestep
read the correction cue, looked for a live row to supersede, found none, and
reported "correction, changed=False". The claim guard took that as a failed
write and replaced his whole answer with "That change did not save on my side
- memory still holds the old version."

He was correcting the question, not a stored fact. A correction with no live
row behind it leaves nothing to enforce, so the answer must stand.
"""
import asyncio

from stick.agent import Stick
from stick.store import Store
from stick.llm import LLM
from test_core import FakeTG, make_cfg


def _app(tmp_path):
    cfg = make_cfg(tmp_path, [])
    return Stick(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())


def _pre(tmp_path, text):
    app = _app(tmp_path)
    return asyncio.run(app._memory_prestep(text, 1))


def test_changing_the_subject_of_the_question_is_not_a_memory_change(tmp_path):
    out = _pre(tmp_path, "actually i meant the rivers of europe, not india")
    assert out.get("kind") is None, out


def test_changing_his_mind_about_what_he_asked_is_not_a_memory_change(tmp_path):
    out = _pre(tmp_path, "no wait, i meant the other one")
    assert out.get("kind") is None, out


def test_correcting_a_detail_inside_the_question_is_not_a_memory_change(
        tmp_path):
    out = _pre(tmp_path, "sorry, i meant the northern rivers, not the southern")
    assert out.get("kind") is None, out


def test_a_real_correction_to_a_stored_fact_still_swaps(tmp_path):
    app = _app(tmp_path)
    app.store.remember("fact", "the electrician is coming at 4pm",
                       source="chat", log_action=False)
    out = asyncio.run(app._memory_prestep("no wait, 5pm not 4pm", 1))
    # a live row with a time in it is a target: the prestep keeps the
    # correction claim, so the guard can hold the reply to the store
    assert out.get("kind") == "correction", out
