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
