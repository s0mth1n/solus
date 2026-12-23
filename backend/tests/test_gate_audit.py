"""A gate fires on the intent it guards, not on a word in the message.

The defect this pins: "what was mom's flight time before?" carries the word
"flight" and a question mark, so the no-origin flight gate answered "Which
city are you flying from?" before the model or memory ever saw the question.
The same class was found before (14 of 26 first-hour sentences never reached
the model). Every gate narrowed here is pinned in BOTH directions: the fact
question reaches the model, and the ask the gate really guards is still
caught, so the guard is not over-corrected into silence.
"""
import asyncio

import pytest

from test_core import make_app, run, _texts


def _send(app, text, mid=1):
    async def go():
        await app.handle({"text": text, "message_id": mid})
        await asyncio.sleep(0.3)

    run(go())


def _app(tmp_path, answer):
    return make_app(tmp_path,
                    {"front": [{"content": answer}] * 6,
                     "memory": [{"content": "NOTHING"}] * 8,
                     "quick": [{"content": answer}] * 4})


# ---------- the flight gate ----------

def test_a_question_about_a_stored_flight_reaches_the_model(tmp_path):
    """The sentence from the report, end to end: a flight he already has a
    fact about, asked as a question. It reaches the model, which answers
    from memory, and nothing asks him for a city."""
    app, srv = _app(tmp_path, "Mom's flight was at 6pm; it's 9pm now.")
    app.store.remember("fact", "mom's flight is at 9pm", source="chat",
                       log_action=False)
    _send(app, "what was mom's flight time before?")
    srv.stop()
    sent = " ".join(_texts(app))
    assert "Which city are you flying from" not in sent, sent
    assert "6pm" in sent, sent


@pytest.mark.parametrize("text", [
    "what was mom's flight time before?",
    "what time is my flight?",
    "when is mom's flight?",
    "what was my flight number",
    "which terminal is the delhi flight from",
    "what time does the flight land?",
    "what did the flight cost?",
    "what gate is my flight from?",
    "how long is the flight?",
    "is my flight delayed?",
    "what was the price of the flight i booked?",
    "when does mom's flight land?",
    "what's the flight time tomorrow?",
])
def test_a_question_about_a_flight_he_has_is_not_a_route_ask(text):
    """A question about a particular flight asks for an attribute of it.
    The city is already known or already stored, so the guard stands down."""
    from stick.agent import _flight_ask_no_origin, _flight_ask_needs_origin
    assert _flight_ask_no_origin(text) is False, text
    assert _flight_ask_needs_origin(text) is False, text


@pytest.mark.parametrize("text", [
    "what flights at 9am IST",
    "flights, send me a PDF",
    "find flights to delhi tomorrow",
    "cheapest flights next week",
    "book me a flight to goa on friday",
    "what flights are there tomorrow",
    "any flights on monday?",
    "show me flights to mumbai",
    "flight options for friday",
    "get me a flight ticket",
    "how much is a flight to goa",
])
def test_a_flight_search_with_no_city_is_still_a_route_ask(text):
    """The other direction: a request for flights that names no city still
    needs the city, because a worker with no route invents one."""
    from stick.agent import _flight_ask_no_origin, _flight_ask_needs_origin
    assert _flight_ask_no_origin(text) is True, text
    assert _flight_ask_needs_origin(text) is True, text


def test_a_flight_ask_with_no_city_still_asks_for_the_city(tmp_path):
    """The guard's own job, end to end: it asks, it builds nothing, and the
    front model is never reached with a route it would have to invent."""
    app, srv = _app(tmp_path, "x")
    _send(app, "what flights at 9am IST", mid=51)
    first = _texts(app)
    assert first and "which city" in first[-1].lower(), first
    _send(app, "flights, send me a PDF", mid=52)
    second = _texts(app)[len(first):]
    assert second and "still need the city" in second[-1].lower(), second
    assert not app.store.tasks(), app.store.tasks()
    srv.stop()


def test_a_flight_statement_is_not_a_route_ask():
    """A possessive statement about a flight is not an ask for flights."""
    from stick.agent import _flight_ask_no_origin
    assert _flight_ask_no_origin(
        "my flight is tomorrow, what should I pack?") is False


# ---------- the day gate ----------

def test_a_landing_time_question_reaches_the_model(tmp_path):
    """"when does mom's flight land?" is a time question about a flight he
    has. It was answered "I don't have a day stored for mom's flight land.
    Tell me the day and I'll note it." - a day question he never asked."""
    app, srv = _app(tmp_path, "It lands at 11:20pm.")
    app.store.remember("fact", "mom's flight is at 9pm", source="chat",
                       log_action=False)
    _send(app, "when does mom's flight land?")
    srv.stop()
    sent = " ".join(_texts(app))
    assert "don't have a day stored" not in sent.lower(), sent
    assert "11:20pm" in sent, sent


def test_a_question_about_a_stored_day_is_still_answered_from_memory(tmp_path):
    """The day gate keeps the job it was built for: a day question about a
    subject memory holds a day for is answered from that row, no job."""
    app, srv = _app(tmp_path, "ok")
    app.store.remember("fact", "the delhi flight is on Monday 14 Dec 2026",
                       source="chat", log_action=False)
    _send(app, "what day is the delhi flight")
    srv.stop()
    sent = " ".join(_texts(app))
    assert "Monday 14 Dec 2026" in sent, sent
    assert not app.store.tasks(), "a day question started a job"


# ---------- the booking/ordering gate ----------

def test_a_question_about_an_order_already_made_reaches_the_model(tmp_path):
    """"what did i order for lunch yesterday?" is a question about an order
    that already happened. It was answered "What do you want to order, and
    where from?" - a new order he never asked for."""
    app, srv = _app(tmp_path, "You ordered the thali from Rupali.")
    _send(app, "what did i order for lunch yesterday?")
    srv.stop()
    sent = " ".join(_texts(app))
    assert "What do you want to order" not in sent, sent
    assert "thali" in sent, sent


@pytest.mark.parametrize("text", [
    "what did i order for lunch yesterday?",
    "did i order the pizza?",
    "is my table booked for tonight?",
    "have we reserved the table?",
])
def test_a_question_about_an_existing_booking_is_not_a_new_booking(text):
    from stick.agent import _book_order_ask
    assert _book_order_ask(text) is False, text


@pytest.mark.parametrize("text", [
    "book a table at the bank street cafe",
    "order a coffee, i am at the bank",
    "book a table for 4 at 7pm",
    "order lunch from swiggy",
    "reserve a table tomorrow",
    "can you book a table for two at the cafe",
])
def test_a_new_booking_ask_is_still_caught(text):
    """The guard's own job: a new booking or order with no place named is
    answered with one question, never a research essay with an invented
    venue."""
    from stick.agent import _book_order_ask, _book_order_line
    assert _book_order_ask(text) is True, text
    assert "?" in _book_order_line(text)


def test_a_booking_ask_with_no_place_still_asks(tmp_path):
    app, srv = _app(tmp_path, "x")
    _send(app, "book a table for 4 at 7pm")
    srv.stop()
    sent = " ".join(_texts(app))
    assert "Which place do you mean" in sent, sent


# ---------- the plan statement gate ----------

def test_a_departure_with_no_flight_named_is_not_a_flight_row(tmp_path):
    """"we leave on friday" was recorded as "the flight is on friday" - a
    plane he never named, and the row then answers his later questions with
    it. The row says the departure, which stays true for a plane, a train or
    a car; the flight row is kept for when he says flight."""
    app, srv = _app(tmp_path, "ok")
    _send(app, "we leave on friday")
    rows = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    srv.stop()
    joined = " | ".join(rows).lower()
    assert "friday" in joined, rows
    assert "flight" not in joined, rows


def test_a_flight_statement_still_records_the_flight(tmp_path):
    app, srv = _app(tmp_path, "ok")
    _send(app, "he flies to delhi on monday")
    rows = [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    srv.stop()
    joined = " | ".join(rows).lower()
    assert "delhi flight" in joined, rows
    assert "monday" in joined, rows
