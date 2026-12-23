"""A figure the user gave us is ground, not an unverified live claim.

Live 12-15, burst of four (merged into one turn): he sent "i need a plan for /
the weekend in pune / with two friends / and a budget of 5000", and the reply
came back as

  "Got it - a Pune weekend plan for two friends under ₹5000. I have not
   checked that, so treat it as unconfirmed. That needs a live page that
   carries it."

The 5000 was his own budget from the same turn. Hedging it tells him we have
not checked something he told us, and asks him for a live page that could not
carry it. A value the user supplied in the conversation is his own record, and
the guard must leave it alone.
"""
import stick.lookup as lookup

TURN = ("[4 messages, one thought]\ni need a plan for\nthe weekend in pune\n"
        "with two friends\nand a budget of 5000")


def test_the_users_own_budget_is_not_hedged():
    reply = "Got it - a Pune weekend plan for two friends under ₹5000."
    out, recs = lookup.back_claims(reply, fetched_ok=False, searched=False,
                                   append=True, user_text=TURN)
    assert out == reply, out
    assert "not checked" not in out
    assert "unconfirmed" not in out
    assert [r["class"] for r in recs] == ["R"], recs


def test_a_live_figure_he_did_not_give_is_still_hedged():
    reply = "Diesel is Rs 92.40 a litre today."
    out, recs = lookup.back_claims(reply, fetched_ok=False, searched=False,
                                   append=True, user_text=TURN)
    assert "not checked" in out or "unconfirmed" in out, out
    assert [r["class"] for r in recs] == ["L"], recs


def test_his_number_does_not_cover_a_different_number():
    # 5000 is his; 6500 is not, and a budget rewritten upward is exactly the
    # kind of claim the guard exists for
    reply = "The weekend will cost ₹6500."
    out, _recs = lookup.back_claims(reply, fetched_ok=False, searched=False,
                                    append=True, user_text=TURN)
    assert "not checked" in out or "unconfirmed" in out, out
