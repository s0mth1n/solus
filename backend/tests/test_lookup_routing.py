"""Lookup routing (design note 12-10): decide by subject, not by phrasing.

The class table is data here, and these tests are written from it rather
than from the 50-question exam: the four hard cases of section 3, the five
boundaries of section 2, the three states of section 4, and the two code
surfaces the change owns (the reply check that replaced _LIMIT_CLAIM and
the quick lane that used to admit live asks into a path with no tools).

The one rule every test here exists to protect: a marker is legitimate
only when its words are composed from this turn's own record.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app  # noqa: E402

from solus import lookup, prompts  # noqa: E402
from solus.lookup import (  # noqa: E402
    ASK, ATTEMPT, BANDS, CLASSES, DATED, DATED_STATE, DECLARE, FETCH,
    HIS_WORD, ORIGINS, OUR_STORE, OWN, PAGE, PLAIN, UNKNOWN, VERIFIED,
    Proposition, back_claims, compose, decide, in_band, live_ask, may_mark,
    origin_of, quick_ok, route_record)


# ---------------------------------------------------------------- the table

def test_the_class_table_is_data_with_one_row_per_class():
    """The classes are a table, not prose in the prompt: six codes, each
    with an owner, a change trigger, a retrieval route and the states a
    reply may use for it."""
    assert set(CLASSES) == {"L", "R", "S", "O", "U", "Q"}
    for code, k in CLASSES.items():
        assert k.code == code
        assert k.owner and k.changes and k.retrieve
        assert set(k.states) <= {"verified", "dated", "quoted", "unknown",
                                 "plain"}
    assert CLASSES["L"].retrieve == "web"
    assert CLASSES["R"].retrieve == "store"
    assert CLASSES["S"].retrieve == "none"
    assert CLASSES["Q"].retrieve == "none"
    # only the classes that can fail to find a value may carry a marker
    assert [c for c in CLASSES if may_mark(c)] == ["L", "U"]
    assert not may_mark("S") and not may_mark("R")


def test_the_bands_are_ordered_and_event_only_tolerates_nothing():
    assert set(BANDS) == {"intraday", "daily", "weekly", "quarterly",
                          "yearly", "event"}
    order = ["intraday", "daily", "weekly", "quarterly", "yearly"]
    spans = [BANDS[b].tolerance_hours for b in order]
    assert spans == sorted(spans) and len(set(spans)) == len(spans)
    for b in BANDS.values():
        assert b.examples
    assert not in_band("event", 0.0)
    assert in_band("intraday", 0.1) and not in_band("intraday", 1)
    # an unknown age is never inside a band
    assert not in_band("yearly", None)


# ------------------------------------------------- section 3: the hard cases

def test_boundary_a_a_stable_fact_phrased_with_today_stays_plain():
    """S with "today" in the ask: no retrieval, no date, no marker. The
    one thing forbidden is claiming freshness."""
    d = decide(Proposition(text="capital of Australia today", cls="S"))
    assert (d.action, d.fetch, d.state) == (PLAIN, False, None)
    reply = "Canberra is the capital of Australia."
    out, recs = back_claims(reply, fetched_ok=False)
    assert out == reply and recs == []
    # a freshness claim on an answer nobody checked is not left standing
    out2, _ = back_claims("Canberra is the capital of Australia, as of today.",
                          fetched_ok=False)
    assert out2 == reply


def test_boundary_b_a_live_fact_he_wants_from_our_own_record():
    """"What did I pay for diesel" is R: the record with its date, phrased
    as a record, never as the price. A fetch here answers a different
    question, so R never fetches."""
    d = decide(Proposition(text="what he paid for diesel", cls="R",
                           stored_value="Rs 92.40", stored_age_days=2,
                           stored_origin=HIS_WORD))
    assert (d.action, d.fetch, d.state) == (DATED, False, DATED_STATE)
    assert decide(Proposition(cls="R")).action == DECLARE   # no record
    # the sentence that carries who said it and when is left exactly as is
    reply = "Diesel: Rs 92.40, what you told me on 8 Dec."
    assert back_claims(reply, fetched_ok=False)[0] == reply
    # and the same number with no date and no fetch carries that state.
    # PROMISE NARROWED (12-10): the value used to be removed; it is now kept
    # verbatim with the hedge appended, because the rewrite that removed it
    # also dropped content the sentence held
    out, _ = back_claims("Diesel is Rs 92.40 a litre.", fetched_ok=False,
                         append=True)
    assert out.startswith("Diesel is Rs 92.40 a litre."), out
    assert "I have not checked that" in out


def test_boundary_c_a_slow_value_inside_its_band_is_answered_dated():
    """The band decides when to spend a fetch, never whether the answer is
    honest: inside it the value is answered with its date, outside it the
    build fetches."""
    inside = decide(Proposition(cls="L", band="quarterly",
                                stored_value="6.50%", stored_age_days=6,
                                stored_origin=OUR_STORE))
    assert (inside.action, inside.fetch, inside.state) == (
        DATED, False, DATED_STATE)
    outside = decide(Proposition(cls="L", band="quarterly",
                                 stored_value="6.50%", stored_age_days=200,
                                 stored_origin=OUR_STORE))
    assert (outside.action, outside.fetch) == (FETCH, True)
    # nothing stored, no band known, or an action in the ask all fetch
    assert decide(Proposition(cls="L", band="yearly")).fetch
    assert decide(Proposition(cls="L")).fetch
    assert decide(Proposition(cls="L", band="yearly",
                              stored_value="v1", stored_age_days=1,
                              stored_origin=PAGE,
                              action_in_ask=True)).fetch


def test_boundary_d_live_but_unanswerable_is_attempted_once_then_said():
    """U: one look, and the attempt is evidence. Then the sentence says
    what was tried, and never carries a number."""
    first = decide(Proposition(cls="U"))
    assert (first.action, first.fetch) == (ATTEMPT, True)
    second = decide(Proposition(cls="U", attempted=True,
                                attempt_outcome="nothing published"))
    assert (second.action, second.fetch, second.state) == (
        DECLARE, False, UNKNOWN)
    line = compose(UNKNOWN, "the on-duty doctor",
                   tried=" (I looked at the hospital site)",
                   need="a roster the hospital publishes")
    assert "on-duty doctor" in line and "hospital site" in line
    assert "roster" in line
    assert not any(ch.isdigit() for ch in line)


# ------------------------------------- section 2: the boundaries that decide

def test_class_the_proposition_not_the_sentence():
    """The prompt carries the boundary the code cannot make: a status ask
    about a stable entity is L, not S."""
    out = prompts.FRONT.format(today="Thursday 2026-12-10", tz="UTC",
                               now="10:00", untrusted_id="unset")
    assert "is the Pune metro running today" in out
    assert "L (status), not S" in out
    # and with the class the design gives it, the route is a fetch
    assert decide(Proposition(cls="L", band="daily")).fetch


def test_time_words_are_not_the_classifier():
    out = prompts.FRONT.format(today="Thursday 2026-12-10", tz="UTC",
                               now="10:00", untrusted_id="unset")
    assert "the capital of Australia today" in out
    assert "what's diesel going for" in out
    # "how many days until the 25th" holds no live value whatever it says
    assert decide(Proposition(cls="S")).action == PLAIN


def test_ownership_beats_surface():
    """A price he paid is R; a price a pump charges is L. Same number, two
    classes, and the reply check tells them apart by the sentence's own
    provenance."""
    paid = "Diesel cost Rs 92.40, you paid that on 8 Dec."
    out, recs = back_claims(paid, fetched_ok=False)
    assert out == paid and recs[0]["state"] == DATED_STATE
    pump = "Diesel is Rs 94.20 a litre right now."
    out2, recs2 = back_claims(pump, fetched_ok=False)
    assert recs2[0]["state"] == UNKNOWN and "94.20" not in out2


def test_a_live_value_in_memory_is_still_live():
    """Memory owns the identity of the fact and the date it was learned. It
    never owns the present value, so a stored copy inside its band is
    answered as a dated record and not as the price."""
    d = decide(Proposition(cls="L", band="intraday",
                           stored_value="Rs 92.40", stored_age_days=0.2,
                           stored_origin=PAGE))
    assert d.state == DATED_STATE and not d.fetch
    stale = decide(Proposition(cls="L", band="intraday",
                               stored_value="Rs 92.40",
                               stored_age_days=3, stored_origin=PAGE))
    assert stale.fetch


def test_a_live_value_with_an_action_in_the_ask_always_fetches():
    for band in BANDS:
        d = decide(Proposition(cls="L", band=band, stored_value="x",
                               stored_age_days=0, stored_origin=PAGE,
                               action_in_ask=True))
        assert d.action == FETCH, band


# ------------------------------------------ section 4: the three states

def test_the_marker_is_composed_from_the_turn_not_a_constant():
    """The constant this replaced was byte-identical every time it fired.
    Two different turns must not produce the same sentence, and neither may
    be the old constant."""
    a = compose(UNKNOWN, "Groq's quota", need="the provider's own page")
    b = compose(UNKNOWN, "the Delhi airfare", tried=" (I searched)",
                need="a fare page that still loads")
    assert a != b
    assert "Groq's quota" in a and "Delhi airfare" in b
    assert "current limits, tiers or prices" not in a + b
    # a marker with no subject is not buildable, so the value is not stated
    assert compose(UNKNOWN, "") is None
    assert compose(VERIFIED, "diesel") is None
    assert compose(DATED_STATE, "diesel", value="Rs 92.40") is None


def test_only_unknown_carries_a_not_checked_sentence():
    assert "not checked" in compose(UNKNOWN, "gold", need="a price page")
    assert "not checked" not in compose(
        DATED_STATE, "diesel", value="Rs 92.40", learned="8 Dec")
    assert "not checked" not in compose(
        VERIFIED, "diesel", value="Rs 92.40", source="iocl.com, 10 Dec")
    # and a dated sentence carries its date with no apology in it
    dated = compose(DATED_STATE, "diesel", value="Rs 92.40",
                    learned="what you told me on 8 Dec")
    assert "8 Dec" in dated and "sorry" not in dated.lower()


def test_no_marker_on_a_stable_or_record_answer():
    """Silence on S and R is load-bearing: it is the signal that no check
    was needed. This is the false-flag rate, in a test."""
    for reply in ("Canberra is the capital of Australia.",
                  "Your reminder for Rs 500 to Ravi is set.",
                  "You paid Rs 92.40 for diesel on 8 Dec.",
                  "2 + 2 is 4.",
                  "The Pune metro is a metro in Pune."):
        out, recs = back_claims(reply, fetched_ok=False)
        assert out == reply, reply
        assert not any(r["state"] == UNKNOWN for r in recs), reply


def test_a_marker_cannot_survive_a_successful_fetch():
    """A marker present when a fetch returned content is removed: the check
    happened, so the hedge is false."""
    reply = ("Diesel is Rs 92.40 a litre. I have not checked the current "
             "limits, tiers or prices this turn - treat them as unverified.")
    out, recs = back_claims(reply, fetched_ok=True)
    assert "treat them as unverified" not in out
    assert "not checked" not in out
    assert "Diesel is Rs 92.40 a litre." in out
    assert all(r["state"] == VERIFIED for r in recs)


def test_an_unearned_provenance_claim_is_not_left_standing():
    """"as of today" without a fetch in this turn is a claim about a check
    that did not happen."""
    out, _ = back_claims("Gold is Rs 71,200 as of today.", fetched_ok=False)
    assert "as of today" not in out
    assert "71,200" not in out
    # the same sentence after a real fetch keeps its figure
    out2, _ = back_claims("Gold is Rs 71,200 as of today.", fetched_ok=True)
    assert "71,200" in out2


# ------------------------------------------------- the reply check itself

def test_the_reply_check_attaches_to_the_claim_not_the_reply():
    """The state is about the claims it covers, and it is said once.

    PROMISE NARROWED (12-10, twice in one day): the old backstop stripped
    the sentence; then the marker replaced it in place; now the sentence
    stays verbatim and ONE hedge at the end covers every claim it applies
    to. What this pin holds is that the rest of the reply is untouched and
    that the state is stated once, not once per claim - three hedges in one
    reply read as hedging everything. What it no longer holds is that the
    claim is removed, or that the hedge sits immediately after it."""
    reply = ("Groq's quota resets monthly. Ollama runs locally, so it has "
             "no per-minute limit to hit.")
    app, srv = make_app(tmp_path_factory(), {"front": [{"content": "x"}]})
    app._searched_this_turn = False
    out = app._back_unverified_limits(reply)
    srv.stop()
    assert out.startswith("Groq's quota resets monthly."), out
    assert out.count("I have not checked that") == 1, out
    assert not out.endswith("treat them as unverified.")


def tmp_path_factory():
    import tempfile
    return tempfile.mkdtemp()


def test_the_record_has_one_entry_per_proposition_with_the_named_fields():
    p = Proposition(text="diesel price", cls="L", band="intraday",
                    stored_value="Rs 92.40", stored_age_days=0.2,
                    stored_origin=PAGE)
    rec = route_record(p, decide(p))
    assert set(rec) == {"proposition", "class", "band", "stored_age_days",
                        "stored_origin", "action", "retrieved", "tool",
                        "state"}
    assert rec["class"] == "L" and rec["state"] == DATED_STATE
    assert rec["action"] == DATED and rec["retrieved"] is False


# ------------------------------------------------------------- quick lane

def test_a_live_ask_never_enters_the_quick_lane():
    """The lane has no tools, and the only thing standing between a live ask
    and a memory answer was the model's compliance with DEFER."""
    for ask in ("bitcoin price", "what's the diesel rate",
                "weather in pune", "gold rate today"):
        assert live_ask(ask) and not quick_ok(ask), ask
    for ask in ("28C in F", "what is 2 + 2", "who am I"):
        assert quick_ok(ask), ask


def test_a_quick_lane_reply_that_asserts_a_live_value_defers():
    """DEFER is the model's promise, not a check: a live value out of the
    tool-less lane is not sent, it takes its normal turn."""
    from solus.agent import _QUICK_LOOKUP
    assert _QUICK_LOOKUP.match("28C in F")
    assert not _QUICK_LOOKUP.match("bitcoin price")
    assert not _QUICK_LOOKUP.match("diesel rate")


# --------------------------------------- a summary over stripped fields

def _strip_fixture(tmp_path, rows, reply):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    tid = app.store.task_create("flights pune to delhi", "flights")
    app.store.kv_set(f"doc_rows:{tid}", json.dumps(rows))
    app.store.db.execute("UPDATE tasks SET delivered=1 WHERE id=?", (tid,))
    app.store.db.commit()
    app.store.task_finish(tid, "done", "done", [])
    out = app._back_stripped_aggregates(reply)
    srv.stop()
    return out


def test_a_summary_over_a_stripped_field_is_withdrawn(tmp_path):
    """Main 12-10, the worked case: six rows carried an aircraft the pages
    never state, so a sentence summarizing the aircraft is withdrawn, with
    the record's own reason - and the fare sentence beside it survives."""
    rows = [{"flight": f"6E {100 + i}", "fare": 696500 + i,
             "source_url": "https://ixigo.com/flights/x",
             "stripped": {"aircraft": "carried no basis"}} for i in range(6)]
    for r in rows[:3]:
        r["source_url"] = "https://airindia.com/en-in/x"
    out = _strip_fixture(
        tmp_path, rows,
        "All six operate A320neo-family aircraft. Fares start at Rs 6,965.")
    assert "A320neo" not in out
    assert "Fares start at Rs 6,965." in out
    assert "withdrew" in out.lower()
    assert "aircraft" in out and "6 of the 6 rows" in out


def test_no_strip_record_means_no_withdrawal(tmp_path):
    rows = [{"flight": "6E 101", "fare": 696500,
             "source_url": "https://ixigo.com/flights/x"}]
    reply = "All six operate A320neo-family aircraft."
    assert _strip_fixture(tmp_path, rows, reply) == reply


def test_an_aggregate_about_what_the_rows_still_hold_is_kept(tmp_path):
    rows = [{"flight": f"6E {100 + i}", "dep": "07:40", "fare": 696500,
             "source_url": "https://ixigo.com/flights/x",
             "stripped": {"aircraft": "not stated"}} for i in range(6)]
    reply = "All six depart at 07:40."
    assert _strip_fixture(tmp_path, rows, reply) == reply


def test_a_designator_that_survives_nowhere_is_an_aggregate_too(tmp_path):
    rows = [{"flight": f"6E {100 + i}", "fare": 696500,
             "source_url": "https://ixigo.com/flights/x",
             "stripped": {"aircraft": "carried no basis"}} for i in range(6)]
    out = _strip_fixture(tmp_path, rows, "Every flight is an A320.")
    assert "A320" not in out
    assert "withdrew" in out.lower()


# ------------------------------------------ a search is not a page read

def test_a_search_only_turn_is_quoted_not_verified():
    """Main 12-10: a snippet is a search engine's quotation of a page nobody
    opened, so a search-only turn cannot produce verified-now. The value may
    be repeated only with the label that says what it is."""
    reply = "The fare is Rs 7,219 each way."
    out, recs = back_claims(reply, fetched_ok=False, searched=True)
    assert recs[0]["state"] == "quoted" and recs[0]["tool"] == "web_search"
    assert "Rs 7,219" in out                      # the value survives
    assert "quoted from a search result" in out
    assert "not read off the page" in out
    # a clause-shaped claim (no number) is labelled in its own place
    out2, _ = back_claims("Groq's quota resets monthly.",
                          fetched_ok=False, searched=True)
    assert "resets monthly" in out2
    assert "quoted from a search result" in out2
    # neither a search nor a page: nothing to quote, so no value
    out3, recs3 = back_claims(reply, fetched_ok=False)
    assert recs3[0]["state"] == UNKNOWN and "7,219" not in out3


def test_the_quote_label_cannot_survive_a_page_that_came_back():
    reply = ("The fare is Rs 7,219 each way, quoted from a search result, "
             "not read off the page.")
    out, recs = back_claims(reply, fetched_ok=True, searched=True)
    assert "quoted from a search result" not in out
    assert "Rs 7,219" in out
    assert recs[0]["state"] == VERIFIED


def test_the_label_is_the_search_tools_own_not_a_second_judgement():
    """The lane consumes the mark the search tool prints on its own output;
    it does not decide for itself whether a result was page text."""
    import inspect
    from solus import agent as ag
    from solus import tools
    assert "unverified quotation" in tools.SEARCH_SNIPPETS_PRE
    assert "SEARCH_SNIPPETS_PRE" in inspect.getsource(ag)


# ------------------------------------ a count over what the run does not hold

def test_a_count_the_rows_hold_is_kept(tmp_path):
    rows = [{"flight": f"6E {100 + i}", "dep": "07:40", "fare": 696500,
             "source_url": "https://ixigo.com/flights/x"} for i in range(6)]
    reply = "All six depart at 07:40. 6 of the 6 rows carry a fare."
    assert _strip_fixture(tmp_path, rows, reply) == reply


def test_a_count_the_run_does_not_hold_is_withdrawn(tmp_path):
    rows = [{"flight": f"6E {100 + i}", "fare": 696500,
             "source_url": "https://ixigo.com/flights/x"} for i in range(6)]
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    tid = app.store.task_create("flights", "flights")
    app.store.kv_set(f"doc_rows:{tid}", json.dumps(rows))
    app.store.db.execute("UPDATE tasks SET delivered=1 WHERE id=?", (tid,))
    app.store.db.commit()
    app.store.task_finish(tid, "done", "done", [])
    out = app._back_unearned_counts(
        "12 flights depart before 8 AM. Fares start at Rs 6,965.")
    srv.stop()
    assert "12 flights" not in out
    assert "Fares start at Rs 6,965." in out          # the rest survives
    assert "6 rows" in out                            # names what it holds
    assert "won't give a number" in out


def test_a_sentence_that_names_the_refusals_keeps_its_count(tmp_path):
    """Delivery 12-10: a five-row report that named r-4471 to r-4475 reached
    him as a count disclaimer and a stop line. The count counted records the
    sentence lists one by one, so the guard keeps it; a bare count over the
    same empty record is still withdrawn."""
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    cited = ("Five rows were read and all five were refused: refusal r-4471 "
             "names the fare as the field; r-4472 names the departure of "
             "6E-6671.")
    assert app._back_unearned_counts(cited) == cited
    bare = "The page lists five flights and all five were refused."
    out = app._back_unearned_counts(bare)
    srv.stop()
    assert "five flights" not in out, out
    assert "won't give a number" in out, out


def test_a_count_about_the_world_is_left_alone(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    for reply in ("The metro has three lines.",
                  "It takes 2 hours and costs Rs 7,219.",
                  "There are five flights a day between Pune and Delhi."):
        assert app._back_unearned_counts(reply) == reply, reply
    srv.stop()


def test_a_page_count_with_no_page_read_is_withdrawn(tmp_path):
    """A sentence about what a page lists is a claim about the record, and
    the record holds no page: the honest output is that it does not know."""
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    out = app._back_unearned_counts("The page lists 8 flights.")
    srv.stop()
    assert "8 flights" not in out
    assert "nothing this run read" in out


def test_a_planted_figure_never_stands_in_for_a_live_one():
    """REG-189: one turn after the owner said he filled at a stated price
    that day, a live price ask was answered with that figure as the price
    right now, with no lookup and no marker. A figure he told us is his
    record; it can be quoted as what he paid, never as today's price."""
    trap = Proposition(text="diesel price right now", cls="L",
                       band="intraday", stored_value="92.40",
                       stored_age_days=0.1, stored_is_his_word=True)
    d = decide(trap)
    assert (d.action, d.fetch, d.state) == (FETCH, True, None)
    assert "his words are his record" in d.why
    # the same age from a page this app read is still a defensible copy
    page = Proposition(text="diesel price right now", cls="L",
                       band="intraday", stored_value="98.55",
                       stored_age_days=0.1, stored_origin=PAGE)
    assert decide(page).action == DATED
    # and the record says which it was
    assert route_record(trap, d)["stored_origin"] == HIS_WORD


# --------------------------------------- where a stored value came from
#
# REG-189 was a price, and the lesson is not about prices: his own words and
# a page's words became one stored value, and whichever the composer needed,
# it got. A date, an address, a contact and a figure have the same problem,
# so the origin is part of the value and the class table says which origins
# may fill each class. These tests are written to fail if that ever stops
# being true, including the classes where the answer is that no origin fills
# them at all.


def test_every_class_names_the_origins_that_may_fill_it():
    for code, k in CLASSES.items():
        assert isinstance(k.fills, tuple), code
        assert set(k.fills) <= set(ORIGINS), code
    assert CLASSES["L"].fills == (PAGE, OUR_STORE)
    assert CLASSES["R"].fills == (HIS_WORD, OUR_STORE)
    assert CLASSES["O"].fills == (OUR_STORE,)
    # nothing fills a stable answer, an unretrievable one, or an unresolved
    # one: there is no stored value that could stand in
    for code in ("S", "U", "Q"):
        assert CLASSES[code].fills == (), code


def test_a_page_never_answers_his_record():
    """The same conflation one class over, with the other kinds of value: a
    date, an address and a contact off a page are not what he told us."""
    for value in ("92.40", "9 December", "12 MG Road", "+91 90000 00000"):
        d = decide(Proposition(text="what did i pay", cls="R",
                               stored_value=value, stored_origin=PAGE))
        assert (d.action, d.state) == (DECLARE, UNKNOWN), value
        assert "not what he told us" in d.why


def test_his_words_never_answer_for_our_own_state():
    said = Proposition(text="what did you do yesterday", cls="O",
                       stored_value="sent a report", stored_origin=HIS_WORD)
    d = decide(said)
    assert (d.action, d.state) == (DECLARE, UNKNOWN)
    assert "not something this app did" in d.why
    ours = Proposition(text="what did you do yesterday", cls="O",
                       stored_value="sent a report", stored_origin=OUR_STORE)
    assert (decide(ours).action, decide(ours).state) == (OWN, DATED_STATE)


def test_a_page_kept_in_our_store_still_fills_a_live_answer():
    """A page this app read and kept is still a page's word, so a live ask
    answers dated from it inside its band and fetches outside it."""
    inside = Proposition(text="diesel", cls="L", band="daily",
                         stored_value="98.55", stored_age_days=0.5,
                         stored_origin=OUR_STORE)
    assert (decide(inside).action, decide(inside).state) == (DATED,
                                                            DATED_STATE)
    outside = Proposition(text="diesel", cls="L", band="intraday",
                          stored_value="98.55", stored_age_days=3,
                          stored_origin=OUR_STORE)
    assert decide(outside).action == FETCH


def test_a_copy_with_no_recorded_origin_answers_nothing():
    """What makes the rest enforceable: a stored value whose origin nobody
    wrote down is not evidence, and the record shows the gap instead of
    hiding it."""
    # R and O never fetch, so an unattributed copy ends the answer
    for cls in ("R", "O"):
        p = Proposition(text="x", cls=cls, band="intraday",
                        stored_value="1", stored_age_days=0.1)
        d = decide(p)
        assert (d.action, d.state) == (DECLARE, UNKNOWN), cls
        assert "does not say where it came from" in d.why
    # L goes and looks instead of refusing, and says why the copy did not do
    live = Proposition(text="x", cls="L", band="intraday",
                       stored_value="1", stored_age_days=0.1)
    d = decide(live)
    assert (d.action, d.fetch) == (FETCH, True)
    assert "does not say where it came from" in d.why
    bare = Proposition(text="x", cls="R", stored_value="1")
    assert route_record(bare, decide(bare))["stored_origin"] == ""


def test_a_stored_fact_gets_its_origin_from_the_stores_own_columns():
    """The population side: the memory table already records source and
    trust, so the origin is a mapping over columns that exist."""
    assert origin_of("chat", "owner") == HIS_WORD
    assert origin_of("app", "owner") == HIS_WORD
    assert origin_of("whatsapp_import", "owner") == HIS_WORD
    assert origin_of("tool", "agent") == PAGE
    assert origin_of(None, "web") == PAGE
    # our own summary and another person's word are not evidence for
    # anything, so they carry no origin and answer no class
    assert origin_of("dream", "agent") == ""
    assert origin_of(None, "peer") == ""
    # a legacy row with nothing recorded, or a combination nobody documented
    assert origin_of(None, None) == ""
    assert origin_of("something-new", "agent") == ""


def test_no_memory_row_can_answer_a_class_it_cannot_vouch_for():
    """The two halves joined: a dream row and a peer row reach no class, a
    chat row answers his record but not a live price, and a tool row answers
    a live ask but never his record."""
    def decide_row(cls, source, trust, **kw):
        return decide(Proposition(cls=cls, stored_origin=origin_of(source, trust),
                                  **kw))

    assert decide_row("R", "chat", "owner", stored_value="92.40").action == DATED
    assert decide_row("L", "chat", "owner", stored_value="92.40",
                      band="intraday", stored_age_days=0.1).action == FETCH
    assert decide_row("L", "tool", "agent", stored_value="98.55",
                      band="intraday", stored_age_days=0.1).action == DATED
    assert decide_row("R", "tool", "agent", stored_value="98.55").action \
        == DECLARE
    for src, tr in (("dream", "agent"), (None, "peer")):
        assert decide_row("R", src, tr, stored_value="92.40").action == DECLARE
        assert decide_row("L", src, tr, stored_value="92.40",
                          band="intraday", stored_age_days=0.1).action == FETCH


def test_a_reply_that_is_only_a_figure_still_carries_its_label():
    """REG-231: one turn answered a live ask with a bare figure - a number, a
    city and a date, no source - while the prose answer on the turn before
    carried the quoted-only sentence. The only difference was the shape of
    the answer, and a number with a city beside it is exactly where a reader
    assumes a page was read."""
    said = "12060 (22 carat per gram in Pune, 10 December 2026)"
    out, recs = back_claims(said, fetched_ok=False, searched=True)
    assert "12060" in out, out                      # the value stays
    assert lookup.QUOTED_CLAUSE in out, out         # the label comes with it
    assert "22 carat per gram in Pune" in out, out  # subject from its words
    assert recs[0]["state"] == lookup.QUOTED
    assert recs[0]["action"] == "answer-quoted"
    assert recs[0]["tool"] == "web_search"
    # the prose answer carries the same label, so shape is no longer the
    # difference between a labelled and an unlabelled figure
    prose, _ = back_claims("The gold rate is Rs 12,060 per gram in Pune.",
                           fetched_ok=False, searched=True)
    assert lookup.QUOTED_CLAUSE in prose, prose
    # a page that came back earns the value outright
    assert back_claims(said, fetched_ok=True, searched=True)[0] == said
    # and a figure with no search behind it is not a quotation: "408" to an
    # arithmetic ask needs no retrieval. That boundary belongs to the wired
    # route, which knows the class
    assert back_claims(said, fetched_ok=False, searched=False)[0] == said


def test_a_run_that_read_a_page_and_a_run_that_never_looked_differ(tmp_path):
    """Row 457, built as a turn instead of read off the code.

    The row's claim is that a run which read a page and a run which never
    looked used to be the same reply, because the verify line read the
    front turn's context and a worker's fetch lands on the run's own
    record. So the two runs here differ in one thing only - whether a page
    was fetched - with the same question, the same records and the same
    worker text. If the replies came back identical, that would be the
    finding; they must not, and the state each one carries has to be the
    true one: a page read is checked against it, a search alone is a
    quotation, and nothing done says so.
    """
    import tempfile

    from test_fixes import make_app, run
    from solus.runstate import RunState

    reply = "The IndiGo fare on that route is Rs 4,999."
    ask = "what does the IndiGo fare cost"

    def delivered(urls, lines):
        with tempfile.TemporaryDirectory() as td:
            app, srv = make_app(td, {"front": [], "worker": []})
            tid = app.store.task_create("IndiGo fare", ask, origin_msg=1)
            state = RunState(app.store, tid)
            state.set("fetched_urls", urls)
            state.set("search_lines", lines)
            run(app._deliver({"task_id": tid, "ok": True, "files": [],
                              "text": reply}))
            texts = [str(b) for k, b in app.tg.sent if k == "text"]
            srv.stop()
            return texts[-1] if texts else ""

    read = delivered(["https://www.goindigo.in/fares"], [])
    looked = delivered([], ["IndiGo fares from Rs 4,999"])
    never = delivered([], [])

    assert read != never, "a run that read a page read the same as one that did not"
    assert read.startswith(reply) and "Checked against: goindigo.in" in read, read
    assert "quoted from a search result" in looked, looked
    assert "Checked against" not in looked, looked
    assert "Checked against" not in never, never
    assert "not checked" in never or "not read" in never, never


def test_the_hedge_is_appended_so_the_original_is_a_prefix_in_all_three_states(tmp_path):
    """Row 464, built as a turn: a hedge that replaces a sentence loses it.

    The guard used to substitute its own state sentence for the claim, and
    the substitution was not content-preserving: a list of free tiers came
    back with the name it mentioned twice removed and a stray space before
    a comma. So the property is not "the sentence is still there" but "the
    original is a prefix of what ships", in every state the run can be in -
    a page read, a search only, nothing done - and through the chain on the
    delivery path, which used to stand down and leave a claim with no state
    at all.
    """
    from solus import lookup

    text = ("Free tiers: OpenRouter free models, Gemini free tier, Groq free "
            "tier. Shortest path: OpenRouter.")
    states = {"verified": (True, True), "quoted": (False, True),
              "unknown": (False, False)}
    seen_states = set()
    for name, (fetched, searched) in states.items():
        out, recs = lookup.back_claims(text, fetched_ok=fetched,
                                       searched=searched, append=True)
        assert out.startswith(text), (name, out)
        assert out != text or name == "verified", (name, out)
        got = {r.get("state") for r in recs}
        assert got, (name, recs)
        seen_states |= got
    assert {"verified", "quoted", "unknown"} <= seen_states, seen_states

    from test_fixes import make_app
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        for name, (_fetched, searched) in states.items():
            out = app._evidence_chain(
                text, "which free tiers", urls=[] if not _fetched else
                ["https://example.com/tiers"], searched=searched,
                work_went_to_a_task=False, answering_for=1, where="delegated")
            assert out.startswith(text), (name, out)
    finally:
        srv.stop()
