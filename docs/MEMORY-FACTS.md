**The rules this describes are in [VISION.md](VISION.md), under Memory.** What stays here is the reference the code consults: the two word lists, and the cases they do not cover. Change a list here first, then the code.

# Memory facts: when two statements are one fact

One question decides a lot of what the store does: when he says a second
thing about the same subject with a different number, is that a **correction**
of one fact, or **two things**? "The rent is 40000" then "the rent is 45000"
is one fact corrected. "The parcel 137 arrived late" then "the parcel 138
arrived late" is two parcels.

The rule lives in code (`_value_swap`, `_value_change`, `_comparable_values`
and `_is_value_number` in `backend/stick/store.py`) and it is owned here: the
two lists below are the rule, not a hint. Change them here first.

## The rule

**A plain number is a value only when a quantity noun comes before it.**
Anything else leaves it in the subject.

- "the rent is 40000" → a value, because rent is on list A.
- "the parcel 137 arrived late" → part of the name, because no quantity word
  is there. Two parcels with different numbers are two facts.
- "the meeting room is 4" → part of the subject: room names a thing and no
  quantity word appears, so the number stays with it.

A clock time ("6pm"), a date ("22nd dec", "22/12") and an amount with its
unit word ("40000 rupees", "₹40000") are values whatever noun they follow:
their shape already says what they are, and no list has to decide.

## Why the default is the safe side

The two ways of being wrong are not equal.

- Reading a **value** as part of the subject leaves **two live rows for one
  fact**. He sees both, the answer may name both, and either can be corrected
  or forgotten. Visible, cheap, fixable.
- Reading part of the **subject** as a value **retires a real fact**. The
  older row is marked superseded, recall stops serving it, and nothing says
  so until he asks for parcel 137 and gets 138.

So the value side has to be earned by a word on list A, never assumed. If a
later change makes a plain number read as a value without a quantity word,
that is this rule being undone, not tightened.

## Why the word next to the number does not decide

A first cut of this rule also let an identifier noun sitting right before the
number keep it in the subject ("parcel 137"), and that is wrong for the input
the comparators actually get. They are handed `_fact_key` tokens, which have
the filler already stripped: "the rent for the flat is 40000" arrives as
`rent flat 40000`, and "flat" then sits next to a number it is nowhere near
in the sentence. The quantity test has no such failure, so the decision is
made on the quantity word alone.

## List A: quantity nouns, where a number is a value

rent, fee, price, cost, balance, total, deposit, rate, salary, age, weight,
temperature, count, quantity, amount, budget, limit, threshold, score,
percentage, distance, duration

## List B: identifier nouns, where a number is part of the subject

invoice, flight, number, order, ticket, booking, ref, id, no, code, serial,
seat, milestone, step, phase, stage, item, chapter, part, round, level,
version, episode, lesson, question, page, slide, row, line, week, day, task,
unit, attempt, draft, revision, parcel, table, file, room, flat, gate, bus,
train, desk, locker, account, card, phone, batch, lot, bin, box, container,
slot, bay

List B is not a veto on list A: a word on both would read as a quantity,
because the quantity list is the only one the plain-number test reads. What
list B does is name the words that make a number a name when no quantity word
is present at all, and the code's other guards (`_value_tokens`,
`_id_numbers`) use it to ask the reverse question - which numbers label an
item rather than state a value.

## A unit that follows the number (12-19)

List A is nouns that sit BEFORE the number ("the rent is 40000"), and the
adjacency argument above is about those nouns. A currency or a unit is a
different thing: it belongs to the value and follows it - "I owe sam 500
rupees". No List A noun is anywhere in that sentence, so the number was read
as part of the subject and the restatement "I owe sam 700 rupees" landed as a
second live fact about his money: the exact wrong-number class this document
exists to prevent.

The rule now: a plain number whose NEXT token is a currency or unit word
(`_AMOUNT_WORDS`: rupees, rs, inr, lakh, crore, dollars, euros, pounds, and
their codes) is a value, whatever the subject says. It is not the adjacency
test the section above rejects, because a unit is not naming the thing - it
is the value's own unit, and it can only follow.

The negatives matter more than the positive here: "the ticket 137" then
"138" is still two tickets, and "order 500" then "order 700" is still two
orders, because neither carries a unit and a number with no unit stays in
the subject.

## The cases the lists do not cover

Both are real, and the default above is what happens today.

- **A noun in neither list.** "The meeting room is 4" then "... is 5", "the
  kiosk 12 is open" then "... 13": no quantity word, so the number stays in
  the subject and the two statements are two facts. That is the safe side,
  and it costs a duplicate row for something like "the wifi password is X"
  followed by "is Y". Adding the noun to list A is how that is fixed, one
  word at a time.
- **A word in both lists.** No word is in both today, on purpose. If one ever
  is, the quantity side wins and the number becomes a value, because that is
  the only list the plain-number test consults.

## What this does not decide

A changed **code** is the known cost of the default: "the gate code is 4417"
then "4418" keeps **two live rows**, because no quantity word is present. It
is a duplicate row he can see, which is the side this rule chooses, but it is
a real correction that no longer replaces at write time. What he reads is
still right: recall recognises the two rows as one subject with two values,
serves the newer one and says "(this replaced the other value he has, from
...)". So the cost is a row, not a wrong answer. If even that turns out to
matter more than the risk of a silent overwrite, the fix is a change cue or
treating a stated code as a value, and it is a decision for the owner of this
doc, not the code.

The write-time **correction route** for a plain-number attribute is the
**model check, not the lexical comparators**. "The gate code is now 4418"
reaches the light model with the old row among its candidates, and the model
can retire it; nothing in the lexical path will, and a change cue makes no
difference there ("is now", "actually" and "no wait" all leave two rows).
That route needs a model configured. Without one the two rows stand and the
answer still names the newer value as the current one, which is what
test_number_subject.py pins.

## How recall ranks, and what that means for a fact with no date

Written down because nobody decided it out loud (12-19), and the next person
should not have to discover it by being surprised.

`store._rank_recall` scores every live row on three things: **relevance**
0.5 (the row's bm25 as a share of the best candidate in that query),
**recency** 0.3 (a 30-day half-life on the row's `ts`), and **trust** 0.2
(owner / agent / web). Superseded rows never come back at all.

What follows from that, and is a product decision even though it was never
written as one:

- **Nothing expires.** `valid_to` exists on the table and nothing sets it
  from a date in the text. A dated fact that has passed - "the dentist is on
  Sunday 20 Dec 2026" - stays live and stays findable afterwards.
- **Nothing is exempt from fading.** A fact with no date at all is not
  treated differently from a dated one: "I owe sam 500 rupees" never goes
  stale, but its recency term halves every month, so after a few months a
  fresher row with a weaker match will outrank it. That is the wrong shape
  for a standing fact and it is the current behaviour, not a design.
- **`pinned` is the only lever.** A pinned row keeps full recency
  (`RECALL_PIN_FULL_RECENCY`), and nothing pins a row on write today.

**Decided 12-19:** an undated standing fact does not expire and is not left
to fade. A fact whose text carries money, a quantity or an obligation is
marked STANDING at write, in the memory table's own `standing` column, and
`_standing_ids` gives those rows full recency; everything else fades as it
does today. It is deliberately not the `pinned` flag: a pinned row is excluded
from the query that retires a corrected fact, so a pinned debt could never be
corrected - tests/test_memory_standing.py::test_a_standing_fact_is_not_pinned
holds that. Recency fading is right for
conversation and wrong for a debt - "I owe sam 500 rupees" must still be there
in March when he asks about it.

## What the memory floor refuses, and why (12-19)

The floor stores his sentence when the composer cannot say it whole. These are
the shapes it deliberately refuses, each decided rather than overlooked:

- **An instruction.** "move it to monday" carries a day and was stored as a
  fact once. An instruction in memory comes back later as something he
  claimed, which is worse than a fact that was dropped - a missing fact he can
  restate, a stored instruction is a claim he never made. The imperative
  openers are named in `_IMPERATIVE`.
- **Small talk about the world.** "the weather is nice today" passed because
  it says "today". The rule is that the when has to attach to something he
  holds; a parser cannot tell the difference, so the world-state subjects are
  named in `_WORLD_STATE` as a proxy, not as a general solution.
- **A tag question.** "the rent is due on the 5th, right?" stores nothing. He
  is checking, not telling; the answer is the model's job.
- **A conditional instruction.** "book the tickets only if they're under
  5000" stores nothing: the condition belongs to the task, not to memory.

Measured on a 42-sentence battery through the real front door with the
extractor answering NOTHING: eight mismatches before the first two rules, five
after, and two of the original eight are the tag question and the conditional
instruction above, which are correct as they stand.
