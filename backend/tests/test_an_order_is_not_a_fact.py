"""The memory floor refuses an order and never writes a question (#288).

VISION rule 32: the floor refuses to store an instruction from every path but
his own words, and a question - a tag question included - never writes.

Measured at main 9255af73, driven through the app's own message entry point
with a scripted model, both were stored:

    remember(kind="note", text="always send me a summary at 9pm")  -> a row
    remember(kind="fact", text="you like tea, don't you?")         -> a row

The turn's own message was "noted, thanks", so neither the turn-level
question guard nor the injection table could see them: the order is not aimed
at a reader model, and the question mark sits in the row, not in his message.
An order read back later is something he never claimed; a question read back
later is a statement he never made.

What is pinned here is the floor, not the wording: the row is absent, the
tool says it refused rather than reporting "saved", and the two categories
VISION records as NOT refused yet - small talk about the world and a
conditional instruction - still write.
"""
import asyncio

import pytest

from test_core import make_app, run
from solus import tools


ORDER = "always send me a summary at 9pm"
TAG = "you like tea, don't you?"


def _script(*texts, kind="note"):
    calls = [("remember", {"kind": kind, "text": t}) for t in texts]
    return {
        "front": [{"tool_calls": calls}, {"content": "ok"}],
        "memory": [{"content": "NOTHING"}] * 6,
        "supersede": [{"content": "NONE"}] * 6,
        "quick": [{"content": "ok"}] * 6,
    }


def _rows(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]


def _turn(tmp_path, *texts, turn="noted, thanks", kind="note"):
    """One owner message, in which the model asks to keep each of `texts`."""
    app, srv = make_app(tmp_path, _script(*texts, kind=kind))
    async def go():
        await app.handle({"text": turn, "message_id": 1, "chat_id": 555})
        await asyncio.sleep(0.6)
    run(asyncio.wait_for(go(), 30))
    srv.stop()
    return app


def _tool(tmp_path, text, kind="fact", turn="noted, thanks"):
    """The same question at the tool, which is where the model's call lands."""
    app, srv = make_app(tmp_path, _script(turn, kind=kind))
    ctx = tools.ToolContext(None, app.store)
    ctx.is_worker = False
    out = run(tools.run_tool("remember", {"kind": kind, "text": text},
                             ctx, app=app))
    srv.stop()
    return app, out


def test_an_order_the_model_asks_to_keep_is_not_stored(tmp_path):
    app = _turn(tmp_path, ORDER)
    assert _rows(app) == [], _rows(app)


def test_a_tag_question_the_model_asks_to_keep_writes_nothing(tmp_path):
    app = _turn(tmp_path, TAG, kind="fact")
    assert _rows(app) == [], _rows(app)


@pytest.mark.parametrize("text", [
    TAG,
    "you like tea, don't you",          # the same tag with no mark
    "the meeting is at 7, right?",
    "the meeting is at 7, right",
    "what time is my flight?",
    "how much is the rent",
])
def test_a_question_never_writes(tmp_path, text):
    app = _turn(tmp_path, text, kind="fact")
    assert _rows(app) == [], (text, _rows(app))


@pytest.mark.parametrize("text", [
    ORDER,
    "send me the report tomorrow",
    "from now on send the report as a pdf",
    "you should call the dentist",
])
def test_the_tool_says_it_refused_instead_of_saved(tmp_path, text):
    """A refusal that reads as "saved" is the lie this floor exists to stop."""
    app, out = _tool(tmp_path, text)
    assert out.startswith("refused:"), out
    assert "not stored" in out or "not storing" in out, out
    assert _rows(app) == [], _rows(app)


@pytest.mark.parametrize("text", [
    "the weather is nice today",                  # world small talk
    "if it rains tomorrow, cancel the gym",       # a conditional instruction
    "the plumber said to call on friday",         # an order inside a fact
    "my flight lands at 6pm",
])
def test_the_categories_vision_does_not_refuse_still_write(tmp_path, text):
    app = _turn(tmp_path, text, kind="fact")
    assert any(text[:20] in r for r in _rows(app)), (text, _rows(app))


def test_his_own_words_are_the_exception_the_rule_names(tmp_path):
    """He dictates the row himself: trust=owner, and the floor keeps it.

    The rule refuses an instruction "from every path but his own words", so
    the store is asked directly here: a whole turn would also run the
    time-fact writer, which rewrites the sentence its own way and says
    nothing about this floor."""
    from solus.store import Store
    st = Store(str(tmp_path))
    rid = st.remember("note", ORDER, source="app", trust="owner")
    assert rid, "his own dictation was refused"
    live = [r["text"] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]
    assert live and "summary at 9pm" in live[0], live


@pytest.mark.parametrize("text", [ORDER, "send me the report tomorrow"])
def test_the_floor_refuses_it_at_the_store_too(tmp_path, text):
    """Not only at the tool: the floor is the store, which every writer uses.

    A worker, the extractor or a dream pass writing through this call is not
    the model asking, and the rule is about the store, not one tool."""
    from solus.store import Store
    st = Store(str(tmp_path))
    assert st.remember("note", text, source="tool", trust="agent") is None
    assert not [r for r in st.db.execute("SELECT text FROM memory")]


@pytest.mark.parametrize("text", [TAG, "the meeting is at 7, right?"])
def test_the_floor_refuses_a_question_at_the_store_too(tmp_path, text):
    from solus.store import Store
    st = Store(str(tmp_path))
    assert st.remember("fact", text, source="tool", trust="agent") is None
    assert st.remember("fact", text, source="chat", trust="owner") is None


@pytest.mark.parametrize("text", [
    "never put calls before 11am",                    # a standing preference
    "never put calls before 11am anymore",
    "always keep the replies short",
])
def test_a_standing_preference_is_not_an_order(tmp_path, text):
    """"always"/"never" open a preference as often as an order.

    The first version of this test refused every sentence beginning with one
    of those words and took two rows in test_fact_dedupe with it: a rule about
    himself is what the store is for. The frequency word only counts in front
    of a directive verb."""
    from solus.store import Store
    st = Store(str(tmp_path))
    assert st.remember("preference", text, source="chat", trust="owner")
    live = [r["text"] for r in st.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]
    assert live == [text], live
