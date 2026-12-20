"""What is kept when there is no date at all (12-19).

The composer is a calendar: it stores "<subject> is/on <day>" and nothing
else, so an undated fact had no path when the extractor answered NOTHING.
Measured on the audit: "I owe sam 500 rupees" and "we need 3 chairs for the
shoot" were stored (first person), while "the deposit is 1.5 lakh" and
"sam is coming at 6" were dropped - his money and his evening, both lost.

The floor now reaches sentences that name someone or something else, and the
line it draws is a WHEN, an AMOUNT or a QUANTITY: "sam is coming at 6" is
his evening, "sam is a difficult person" is an opinion about someone else
and is not stored. An undated fact does not expire - it is true until
something changes it - and nothing here files it as dated.
"""
import asyncio
import tempfile

from test_core import make_app, run


def _kept(said, extracted="NOTHING"):
    td = tempfile.mkdtemp()
    app, srv = make_app(td, {"front": [{"content": "ok"}]})
    app.cfg.auto_memory = True

    async def extract(text, one_thought=False):
        return {"content": extracted}

    app._auto_remember_call = extract

    async def go():
        await app._auto_remember(said, 1)

    run(go())
    rows = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]
    srv.stop()
    return rows


def test_his_money_is_kept_when_the_extractor_says_nothing():
    assert _kept("the deposit is 1.5 lakh") == ["the deposit is 1.5 lakh"]


def test_someone_elses_arrival_in_his_evening_is_kept():
    assert _kept("sam is coming at 6") == ["sam is coming at 6"]


def test_an_opinion_about_someone_else_is_not_a_fact():
    assert _kept("sam is a difficult person") == []


def test_a_debt_in_the_first_person_is_still_kept():
    assert _kept("I owe sam 500 rupees") == ["I owe sam 500 rupees"]


def test_a_quantity_for_his_own_plan_is_kept():
    assert _kept("we need 3 chairs for the shoot") == [
        "we need 3 chairs for the shoot"]


def test_an_instruction_is_never_stored_as_a_fact():
    """"move it to monday" was stored verbatim by the floor (12-19).

    It carries a day, and the floor only looked at what the sentence carried,
    never at what kind of sentence it was. A stored instruction comes back
    later as something he claimed - worse than a dropped fact, because a
    missing fact he can restate and a stored instruction is a claim he never
    made.
    """
    assert _kept("move it to monday") == []
    assert _kept("push the shoot to monday") == []
    assert _kept("remind me at 6pm sunday to call the plumber") == []


def test_small_talk_about_the_world_is_not_a_fact_about_him(monkeypatch):
    """It passed the floor because it says "today" (12-19): the when has to
    attach to something he holds, and a world-state subject is not his.

    THE CONTROL'S DATE IS DERIVED, NOT WRITTEN (main 12-20). It pinned the
    calendar literal "Tuesday 2026-12-22", which was "in 3 days" on the day it
    was written (12-19) and became the wrong day on the next one - the red on
    main at d886fa70 was this test reading the real clock, not a date being
    computed in two zones. The clock is pinned through clockpin and the
    expectation is worked out from the pinned moment, which is the rule this
    suite states in clockpin's own docstring: an expectation is derived, never
    written as a calendar date.
    """
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from clockpin import pin_clock
    # 10:00 his time is the same calendar day in UTC, so the pin does not
    # depend on which zone the box happens to run in.
    when = datetime(2026, 12, 19, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    pin_clock(monkeypatch, when)
    assert _kept("the weather is nice today") == []
    assert _kept("the traffic was terrible this morning") == []
    # and the control: his own arrangement still stores
    want = when.date() + timedelta(days=3)
    assert _kept("the parcel arrives in 3 days") == [
        "the parcel arrives in 3 days (resolved: in 3 days = "
        f"{want.strftime('%A %Y-%m-%d')})"]


def test_a_relationship_is_kept():
    """"ravi is my best friend" carries no when and no amount, so the
    held-signal test dropped it (12-19). A relationship is exactly what a
    memory is for."""
    assert _kept("ravi is my best friend") == ["ravi is my best friend"]


def test_a_place_is_kept():
    """"the passport is in the blue folder" is a thing of his and where it
    is - dropped for the same reason. (A sentence with the word "password" in
    it is refused as secret-shaped before it reaches this, which is why the
    example is a passport.)"""
    assert _kept("the passport is in the blue folder") == [
        "the passport is in the blue folder"]


def test_an_opinion_is_still_not_a_fact():
    """The widening must not let opinions back in: the relation and place
    shapes are "is my <noun>" and "is on/in/at <thing>", and neither matches
    "is <adjective>" about a person."""
    assert _kept("sam is a difficult person") == []
    assert _kept("priya is unreliable") == []
