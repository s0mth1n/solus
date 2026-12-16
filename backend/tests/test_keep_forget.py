"""Keep this forever, and forget everything about a subject.

The keep cue and the subject forget already exist in the store: pin_subject,
forget_now, forget_report, forget_preview. What this file holds is the part
around them that was missing: the pinned fact is read into the prompt every
turn rather than only as a recall result, the housekeeping sweep cannot roll
it into the digest, the reply is the store's line rather than the model's
(including on a turn with no model), his own instruction runs whatever
auto_memory says, and a keep goes in front of the answer instead of in place
of it.
"""
import asyncio
import time

from solus import budget
from solus.agent import Solus
from solus.store import Store
from solus.llm import LLM
from test_core import FakeTG, make_cfg


def _app(tmp_path, **kw):
    cfg = make_cfg(tmp_path, [], **kw)
    return Solus(cfg, Store(cfg.data_dir), LLM(cfg), FakeTG())


def _pre(app, text, msg_id=1):
    return asyncio.run(app._memory_prestep(text, msg_id))


def _facts(app):
    return app.store.db.execute(
        "SELECT text, pinned FROM memory WHERE superseded_by IS NULL "
        "ORDER BY id").fetchall()


def _pin_flat(app):
    # two live rows about one subject: same-subject values collapse in the
    # store, so the second is about a different part of the flat
    app.store.remember("fact", "the flat deposit is 40000", source="chat",
                       log_action=False)
    app.store.remember("fact", "the flat rent is due on the 5th",
                       source="chat", log_action=False)


# ---- keep ----

def test_keep_pins_the_subject_and_names_what_was_kept(tmp_path):
    app = _app(tmp_path)
    _pin_flat(app)
    out = _pre(app, "keep the flat forever")
    assert out.get("kind") == "pin", out
    assert out.get("changed") is True, out
    assert [r["pinned"] for r in _facts(app)] == [1, 1], _facts(app)
    assert "Kept for good" in app._keep_line
    assert "the flat deposit is 40000" in app._keep_line


def test_a_kept_fact_is_in_the_prompt_every_turn(tmp_path):
    app = _app(tmp_path)
    _pin_flat(app)
    assert "Kept for good" not in app._front_messages("hello")[0]["content"]
    _pre(app, "keep the flat forever")
    system = app._front_messages("hello")[0]["content"]
    assert "Kept for good" in system
    section = system.split("Kept for good", 1)[1]
    assert "the flat deposit is 40000" in section.split("\n\n")[0]


def test_a_kept_fact_survives_the_housekeeping_sweep(tmp_path, monkeypatch):
    """The sweep rolls the oldest rows into a digest and deletes them. A
    pinned row is not a candidate: "keep this forever" is a promise the
    budget cannot overrule."""
    monkeypatch.setattr(budget, "MAX_MEMORY_ROWS", 5)
    app = _app(tmp_path)
    _pin_flat(app)
    _pre(app, "keep the flat forever")
    for i in range(20):
        app.store.remember("fact", f"passing fact number {i}", source="chat",
                           log_action=False)
    rolled = budget._memory(app.store, app.cfg.data_dir, time.time(), False)
    assert rolled, "the sweep did not run, so the test proves nothing"
    kept = [r for r in _facts(app) if "flat" in r["text"]]
    assert len(kept) == 2 and all(r["pinned"] for r in kept), _facts(app)
    assert any("deposit" in x for x in app.store.pinned_facts())


def test_a_kept_fact_survives_compression(tmp_path):
    app = _app(tmp_path)
    _pin_flat(app)
    _pre(app, "keep the flat forever")
    assert "the flat deposit is 40000" in \
        app._front_messages("hello")[0]["content"]
    app.store.chat_summary_set(
        "He asked about the deposit and I answered.", 100)
    after = app._front_messages("hello")[0]["content"]
    assert "Earlier in this chat" in after
    assert "the flat deposit is 40000" in after.split("Kept for good", 1)[1]


def test_the_plain_keep_command_answers_with_the_store_line(tmp_path):
    from test_core import run

    app = _app(tmp_path)
    _pin_flat(app)
    run(app.handle({"text": "keep the flat forever", "message_id": 1}))
    said = [b for k, b in app.tg.sent if k == "text"]
    assert said, "no reply went out"
    assert said[-1].startswith("Kept for good"), said[-1]
    assert "the flat deposit is 40000" in said[-1]


def test_keep_with_no_model_reachable_still_answers(tmp_path):
    """An outage must not swallow his instruction: the store work is local,
    so the line goes out instead of "no model is reachable"."""
    from test_core import run

    app = _app(tmp_path)
    _pin_flat(app)
    run(app.handle({"text": "keep the flat forever", "message_id": 1}))
    said = [b for k, b in app.tg.sent if k == "text"]
    assert said and said[-1].startswith("Kept for good"), said
    assert [r["pinned"] for r in _facts(app)] == [1, 1]


def test_a_compound_keep_still_answers_the_rest(tmp_path):
    """A keep is an acknowledgement, so it goes in front of the answer: the
    fact is kept and the other half of the message is still answered."""
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [{"content": "24 degrees and clear."}])
    # the extraction half is what auto_memory governs; his own instruction
    # must run without it
    app.cfg.auto_memory = False
    try:
        app.store.remember("fact", "the flat deposit is 40000", source="chat",
                           log_action=False)
        run(app.handle({"text": "keep the flat forever, and what's "
                                "the weather", "message_id": 1}))
        said = [b for k, b in app.tg.sent if k == "text"]
        assert said, "no reply went out"
        assert said[-1].startswith("Kept for good"), said[-1]
        assert "the flat deposit is 40000" in said[-1]
        assert "24 degrees and clear." in said[-1]
        assert [r["pinned"] for r in _facts(app)] == [1]
    finally:
        srv.stop()


# ---- forget a subject ----

def test_forget_a_subject_removes_the_rows_and_names_what_went(tmp_path):
    app = _app(tmp_path)
    _pin_flat(app)
    app.store.remember("fact", "the car needs a service", source="chat",
                       log_action=False)
    out = _pre(app, "forget everything about the flat")
    assert out.get("kind") == "forget", out
    assert out.get("changed") is True, out
    line = app._forget_line or ""
    assert "Removed 2 facts about the flat" in line, line
    assert not [r for r in _facts(app) if "flat" in r["text"]]
    assert [r["text"] for r in _facts(app)] == ["the car needs a service"]


def test_forget_leaves_a_kept_fact_and_says_it_did(tmp_path):
    app = _app(tmp_path)
    # one fact kept, one left unkept, both about the same subject
    app.store.remember("fact", "the flat deposit is 40000", source="chat",
                       log_action=False)
    _pre(app, "keep the flat deposit forever")
    app.store.remember("fact", "the flat rent is due on the 5th", source="chat",
                       log_action=False)
    out = _pre(app, "forget everything about the flat")
    assert out.get("changed") is True, out
    assert [r["text"] for r in _facts(app)
            if "deposit is 40000" in r["text"]], "a kept fact was removed"
    line = app._forget_line or ""
    assert "Removed 1 fact" in line, line
    assert "pinned fact" in line and "stayed" in line, line


def test_forget_with_nothing_matching_claims_no_sweep(tmp_path):
    app = _app(tmp_path)
    _pin_flat(app)
    out = _pre(app, "forget everything about the yacht")
    assert out.get("kind") == "forget", out
    assert out.get("changed") is False, out
    assert not app._forget_line, app._forget_line


def test_forget_runs_with_auto_memory_off(tmp_path):
    from test_core import make_app, run

    app, srv = make_app(tmp_path, [{"content": "Done."}])
    app.cfg.auto_memory = False
    try:
        _pin_flat(app)
        run(app.handle({"text": "forget everything about the flat",
                        "message_id": 1}))
        said = [b for k, b in app.tg.sent if k == "text"]
        assert said and said[-1].startswith("Removed 2 facts"), said
        assert not [r for r in _facts(app) if "flat" in r["text"]]
    finally:
        srv.stop()
