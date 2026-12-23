"""A turn that needs a tool does not go to the light model (12-17).

_effort_tier decides the tier by length: under 50 bytes with no reasoning
word is "simple", and simple is the light model. Measured over 28 short
asks that need a tool, 22 came back simple - "set a daily reminder at 12:30
am to check the box" (49 bytes), "email Priya the invoice", "book a table
for 4 at 8", "pay the electricity bill", "delete the 7am reminder",
"what's on my calendar today" and the rest. He asked for a reminder on a
build carrying the delegation fix and heard "that reminder change did not
go through": the light model answered, no tool was called, and nothing was
written.

Two rules, because one is not enough:
  - the predicate: whatever put a tool on this turn also takes the light
    model off it, using the same test the delegation rule uses
    (_added_only or _sched_turn), so a phrasing nobody thought of cannot
    defeat it;
  - the backstop: a light answer that claims an action and made no tool
    call is re-run on the normal model, once, so the class is closed by
    behaviour for the asks the predicate cannot see (a base front tool
    named in short words, like "forget what I said about the car").

The light text is buffered, never streamed, so the re-run replaces the
answer instead of arriving after it.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stick.agent import (_effort_tier, _light_claim,  # noqa: E402
                         _names_tool_work)
from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 23, 50, tzinfo=IST)

#: the asks the table was measured on, and the tier each one got. A tier of
#: "simple" here is the bug: the light model answered all of them with no
#: tool call.
SHORT_TOOL_ASKS = [
    "set a daily reminder at 12:30 am to check the box",
    "email Priya the invoice",
    "forget what I said about the car",
    "remember the wifi is solus123",
    "book a table for 4 at 8",
    "what's on my calendar today",
    "how many steps today",
    "search my email for the invoice",
    "cancel my 5pm",
    "send Priya the doc",
    "pay the electricity bill",
    "delete the 7am reminder",
    "list my reminders",
    "make a note: keys are in the drawer",
    "mute the group for an hour",
]


def test_the_short_tool_asks_are_the_ones_that_went_light():
    """The table, as a test: these are all "simple" by length, which is why
    the turn-level rule is needed - the tier alone cannot know."""
    simple = [a for a in SHORT_TOOL_ASKS if _effort_tier(a) == "simple"]
    assert len(simple) >= 14, simple


def _app(tmp_path, answers):
    """A front door whose model answers from a list, one per call."""
    queue = list(answers)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step], "worker": [step]})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))
    app.events = events
    return app, srv


def _drive(app, srv, text):
    async def go():
        await app.handle({"text": text, "message_id": 1})
        for _ in range(60):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app.events


def test_a_short_reminder_ask_is_not_a_light_turn(tmp_path):
    """The live failure: 49 bytes, tier simple, and the light model answered
    with no tool call. The turn carries a schedule tool, so it is not light."""
    # A TIME AND NO CADENCE (12-17): a cadence with a resolved time is set by
    # the product itself now, before the model turn, so a test of what the
    # MODEL is given has to use a reminder ask the model still gets. The rule
    # under test - a reminder ask is never a light turn - is unchanged.
    app, srv = _app(tmp_path, [{"content": "Set for 12:30 am."}])
    events = _drive(app, srv, "set a reminder at 12:30 am to check the box")
    names = [e for e, _f in events]
    assert "light_turn_needs_tools" in names, names
    turns = [f for e, f in events if e == "llm_turn"]
    assert turns and all(f.get("light") is False for f in turns), turns


def test_a_short_chat_turn_stays_light(tmp_path):
    """The rule is about tool work, not about short asks: ordinary chat still
    takes the fast model, or the rule would cost a slow turn on every line."""
    app, srv = _app(tmp_path, [{"content": "Pretty good. You?"}])
    events = _drive(app, srv, "how are you")
    turns = [f for e, f in events if e == "llm_turn"]
    assert turns and turns[0].get("light") is True, turns
    assert "light_turn_claim_retry" not in [e for e, _f in events]


def test_a_light_claim_is_re_run_once_on_the_normal_model(tmp_path):
    """The backstop: "forget what I said about the car" adds no tool and names
    no schedule, so the predicate cannot see it. A light answer that says it
    was done is not an answer: the turn runs again on the normal model."""
    # a chat ask, so the ask-side predicate leaves it light on purpose: the
    # backstop is what catches a light answer that claims work anyway
    app, srv = _app(tmp_path, [{"content": "Saved."},
                               {"content": "Do you mean the car note?"}])
    events = _drive(app, srv, "how are you")
    names = [e for e, _f in events]
    assert "light_turn_claim_retry" in names, names
    turns = [f for e, f in events if e == "llm_turn"]
    assert [f.get("light") for f in turns] == [True, False], turns
    retries = [f for e, f in events if e == "light_turn_claim_retry"]
    assert retries and "saved" in str(retries[0].get("claim", "")).lower()


def test_the_re_run_is_bounded_to_one(tmp_path):
    """A model that claims twice does not loop: one re-run, then the answer
    stands. A loop here would spend the turn's budget on a liar."""
    app, srv = _app(tmp_path, [{"content": "Saved."},
                               {"content": "Saved."},
                               {"content": "Saved."}])
    events = _drive(app, srv, "how are you")
    turns = [f for e, f in events if e == "llm_turn"]
    assert len(turns) == 2, [f.get("light") for f in turns]
    retries = [f for e, f in events if e == "light_turn_claim_retry"]
    assert len(retries) == 1, retries


def test_the_claim_test_knows_the_reminder_lie():
    """The branch's own failure was a reminder, and the page verbs do not
    know its shapes. The test reuses the families already in the tree - the
    reminder guard's, the schedule guard's, the action-claim table - rather
    than a second list that would drift from them."""
    caught = [
        "Your reminder is set for 12:30 am.",
        "I've set a reminder for 12:30 am",
        "Reminder created for 12:30 am",
        "I have added the reminder",
        "I sent Priya the invoice.",
        "Done - forgotten.",
    ]
    missed = [t for t in caught if not _light_claim(t)]
    assert not missed, missed


def test_ordinary_chat_is_not_a_claim():
    """The backstop must not fire on answers that claim nothing, or every
    light turn would spend a second call."""
    for t in ["It is 11:50 pm.", "Pretty good. You?", "Two of them.",
              "It's 24 degrees and clear."]:
        assert not _light_claim(t), t


def test_the_two_backstop_only_arms():
    """The gate drove these and both went out as his only answer. They are
    caught in the backstop and nowhere else: widening the reminder guard's
    own patterns would change what he reads on every turn."""
    for t in ["I've scheduled it", "Scheduled it", "Saved", "Saved.",
              "Noted."]:
        assert _light_claim(t), t


def test_an_ask_that_names_tool_work_is_not_light(tmp_path):
    """The ask side is the one that cannot be defeated by phrasing: the
    words come from the tool registry, not from a list. "save that" and
    "schedule it for 7am" produced the two answers above; their asks must
    never reach the fast model in the first place."""
    for ask in ["schedule it for 7am", "save that",
                "forget what I said about the car", "what's the weather"]:
        assert _names_tool_work(ask), ask
    app, srv = _app(tmp_path, [{"content": "ok"}])
    events = _drive(app, srv, "save that")
    names = [e for e, _f in events]
    assert "light_turn_needs_tools" in names, names
    turns = [f for e, f in events if e == "llm_turn"]
    assert turns and all(f.get("light") is False for f in turns), turns


def test_the_tool_vocabulary_does_not_swallow_ordinary_chat():
    for ask in ["how are you", "thanks", "what time is it",
                "I am tired today", "what do you think about the new phone"]:
        assert not _names_tool_work(ask), ask


#: tool work named in the work's words, which no tool NAME contains
INTENT_ASKS = [
    "cancel my 5pm", "move it to Thursday", "pay the electricity bill",
    "book a table", "email him", "set an alarm", "make me a pdf",
    "turn off the lights", "who is Priya", "summarise this page",
    "please cancel it", "can you move it to Thursday",
]

#: the everyday sentences a verb arm must not fire on: a subject in front of
#: the verb, or the verb used as a noun
CHAT_SENTENCES = [
    "I moved last week", "he paid me back", "book club was fun",
    "the book was good", "paid leave starts Monday", "cancel culture is odd",
    "how are you", "thanks", "what time is it", "I am tired today",
    "who is the president",
]


def test_an_ask_named_in_the_works_words_is_tool_work():
    """The registry vocabulary knows the nouns a tool is named after. It does
    not know the verbs of intent - "cancel", "move", "pay" - because a tool
    is named for the thing and a person asks with the action."""
    missed = [a for a in INTENT_ASKS if not _names_tool_work(a)]
    assert not missed, missed


def test_a_verb_arm_does_not_fire_on_everyday_sentences():
    """A verb list that fires on chat makes every turn slow, which he would
    feel. Position and object shape are what keep it out: the verb must open
    the ask and take an object the assistant can act on."""
    tripped = [a for a in CHAT_SENTENCES if _names_tool_work(a)]
    assert not tripped, tripped


def test_the_three_letter_nouns_are_kept():
    """The four-letter floor that keeps "the" and "you" out would drop these,
    and no ask shares them with a tool name."""
    for a in ["make me a pdf", "read that aloud with tts", "transcribe with asr"]:
        assert _names_tool_work(a), a


def test_a_move_ask_does_not_reach_the_fast_model(tmp_path):
    """Driven end to end: the gate measured this one going light, and the
    light answer "Moved it to Thursday" passes the backstop."""
    # THE PROPERTY, NOT THE ROUTE (12-19). Since 12-18 the product answers
    # "move it to Thursday" itself, before any model turn: a vague subject is
    # asked about ("What is it you want moved to Thursday?"), so no turn ran
    # and the gate this test watched never had a turn to gate. What the test
    # is for still holds and is what it pins now: the fast model never
    # answers a move ask. If a model turn does run, it is the normal one and
    # the gate said why; if none runs, the product answered it in code.
    app, srv = _app(tmp_path, [{"content": "Moved it to Thursday"}])
    events = _drive(app, srv, "move it to Thursday")
    names = [e for e, _f in events]
    turns = [f for e, f in events if e == "llm_turn"]
    assert all(f.get("light") is False for f in turns), turns
    if turns:
        assert "light_turn_needs_tools" in names, names
    else:
        assert "answered_without_front_turn" in names, names


#: the answers the gate measured passing the backstop, all of them a past
#: tense the stem does not produce
INTENT_CLAIMS = [
    "Moved it to Thursday", "I moved it to Thursday",
    "Paid the electricity bill", "I have paid the bill",
    "Cancelled the 5pm one", "Booked a table for two",
    "Emailed him the invoice", "Set the reminder for 8pm", "I've sent it",
]

#: chat replies that mention the same words and claim nothing: a third-person
#: subject, a time instead of an object, or the verb used as a noun
CHAT_REPLIES = [
    "I moved last week", "he paid me back", "book club was fun",
    "she set the table", "the weather is nice today", "how are you",
    "thanks", "I am tired today", "what time is it", "Pretty good. You?",
]


def test_the_answer_side_uses_the_same_vocabulary():
    """One vocabulary, two uses: the ask side fires on the noun alone (an ask
    naming the work is the work), the answer side needs the completion shape
    (a reply can mention the weather without claiming anything)."""
    missed = [t for t in INTENT_CLAIMS if not _light_claim(t)]
    assert not missed, missed


def test_a_chat_reply_does_not_claim_an_action():
    tripped = [t for t in CHAT_REPLIES if _light_claim(t)]
    assert not tripped, tripped


def test_a_chat_ask_does_not_claim_an_action():
    """The answer side is clean on all of them. The ask side is clean too,
    except one named trade below."""
    tripped = [t for t in CHAT_REPLIES if _names_tool_work(t)]
    assert tripped == ["the weather is nice today"], tripped


def test_the_named_trade_on_the_ask_side():
    """An ask that contains a registry word is tool work - that is the rule
    that cannot be defeated by phrasing. "the weather is nice today" is the
    price of it: one slower turn on a remark about the weather, never a
    wrong answer. Named here so it is a decision rather than a surprise."""
    assert _names_tool_work("the weather is nice today")


#: the answer shapes the gate turned around: a position rule that knows one
#: order fails CLOSED on the others - the claim stands and no re-run happens
INVERTED_CLAIMS = [
    "That one, I moved to Thursday.",
    "The 5pm, cancelled.",
    "It has been moved to Thursday.",
]


def test_the_inverted_answer_shapes_are_claims_too():
    """Each of these is one arm: a leading clause before the verb, the object
    first, and the passive. The ask side fails open (a missing word only
    means the light turn happens and the net still gets a chance); the answer
    side fails closed, which is why its shapes have to be pinned."""
    missed = [t for t in INVERTED_CLAIMS if not _light_claim(t)]
    assert not missed, missed


def test_the_inverted_arms_do_not_fire_on_chat():
    for t in CHAT_REPLIES:
        assert not _light_claim(t), t


#: the subjectless shapes a terse model produces - no subject, so every arm
#: that wants a first person misses them
SUBJECTLESS_CLAIMS = [
    "Moved to Thursday, that one.",
    "Moved.",
    "The 5pm is now at 6.",
    "Set for 8:15.",
    "Put on the list.",
]


def test_the_subjectless_claims_are_caught():
    missed = [t for t in SUBJECTLESS_CLAIMS if not _light_claim(t)]
    assert not missed, missed


def test_the_subjectless_arm_does_not_fire_on_chat():
    for t in CHAT_REPLIES:
        assert not _light_claim(t), t
def _whiteboard_png(tmp_path, w=60, h=40):
    """A real PNG. zlib+struct only, so the test needs no imaging library."""
    import struct
    import zlib
    raw = b""
    for y in range(h):
        raw += b"\x00" + bytes([255 if (x // 20 + y // 15) % 2 else 40
                                 for x in range(w)])

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    p = tmp_path / "whiteboard.png"
    p.write_bytes(png)
    return p


def test_a_photo_turn_reaches_the_model(tmp_path):
    """A PHOTO TURN'S user_content IS A LIST OF PARTS, NOT A STRING (live
    12-17). The ask-side predicate called .lower() on it and raised
    AttributeError before the model was called, so every photo got
    "something broke on my side". The neighbour rule - the reminder filter -
    is guarded with isinstance at its call site; this one was not.

    Every probe and every other test in this file passed a string, which is
    why nothing caught it: the predicate runs on EVERY front turn, so the
    test has to drive the shape a photo turn actually has, through the front
    door."""
    app, srv = _app(tmp_path, [{"content": "It says GATE 4."}])
    app.cfg.providers[0].vision = True
    app.llm._eyes = {pr.name: True for pr in app.cfg.providers}
    p = _whiteboard_png(tmp_path)

    async def go():
        await app.handle({"text": "what does the note in this photo say?",
                          "message_id": -11, "source": "app",
                          "app_attachments": [{"name": "whiteboard.png",
                                               "mime": "image/png",
                                               "path": str(p)}]})
        for _ in range(60):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    assert srv.requests, "the photo turn never reached the model"
    seen = " ".join(str(b) for _k, b in app.tg.sent)
    assert "broke on my side" not in seen, seen[-300:]
