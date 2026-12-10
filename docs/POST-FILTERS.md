# The reply post-filters

Every `_back_*` filter that can change a reply before the owner reads it, and
the one place they run.

This file used to classify the front turn's own chain of fifteen calls. That
chain no longer exists: `_evidence_chain` (agent.py) is the single chain, with
one record of what the run holds (`_guard_ctx`: urls, whether it searched, the
result count, which task this answer is for, whether the work went to a task,
and the scope words), and it runs the same steps on every path - the front
turn's reply and the answer delivered for a delegated run. A guard added at an
old call site instead of as a step is the fault the chain exists to prevent,
and `test_no_guard_in_the_chain_reaches_past_the_guard_record` pins it: only
the `_guard_*` accessors may know where a value comes from.

## The steps, in the order they run

| # | step | what it can do to the reply | what arms it |
|---|---|---|---|
| 1 | `_back_check_back_promise` | withdraws the promise, or creates the reminder; leaves a promise whose check is already scheduled | a check-back promise in the reply |
| 2 | `_back_reminder_claim` | withdraws a reminder change with no store change behind it | a reminder verb in the reply |
| 3 | `_back_flight_origin` | cuts route and fare sentences, asks for the origin | a route in the reply and no origin in the ask |
| 4 | `_back_running_names` | rewrites a count into the task titles, or corrects a count the store contradicts | a running count in the reply |
| 5 | `_back_verify_line` | appends "Checked against: <domain>" | a figure in the reply and pages this run fetched |
| 6 | `_back_unread_pages` | deletes the sentence crediting a page that came back unusable, names the address | a page named in the reply that this run fetched and got nothing usable from |
| 7 | `_back_unheld_sources` | strips citation words, appends the misattributed marker | "according to / per / sources:" naming a source no page supports |
| 8 | `_back_page_absence_claims` | withdraws an absence claim, appends what the page does carry | "does not list/contain/state" about a page this run holds |
| 9 | `_back_unverified_limits` | appends the state of a price, limit or dated claim | such a claim in the reply |
| 10 | `_back_stripped_aggregates` | withdraws a summary of a field the run stripped | a summary of a stripped field |
| 11 | `_back_unearned_counts` | withdraws a count the run does not hold | a count over material the run never read |
| 12 | `_back_expired_offers` | drops an offer sentence whose own end date has passed | a past date in a sentence about an offer |
| 13 | `_back_price_asof` | appends "as of <date the page was read>" | a price in the reply and a page this run read |
| 14 | `_back_rule_clash` | replaces a bare ack with the stored-rule question | a booking ask, a bare ack, a stored weekday rule |
| 15 | `_strip_injected` | removes text addressed to the agent rather than to the owner | an instruction-shaped span |

## The order, as a rule

The order is a rule, not an artefact of how the list happens to be written
today. Reordering is a change to what the owner reads.

1. **Shape before content.** A filter that decides whether the text is an
   answer at all runs before one that annotates it. The empty, ack and
   referent checks are in the delivery path and run before the chain.
2. **Withdrawal before annotation.** A filter that removes a false claim runs
   before one that adds a true statement, so an added line never vouches for a
   sentence that is about to be withdrawn.
3. **Specific before general, on the same subject.** `unread_pages` (a page
   this run fetched and got nothing usable from) runs before `unheld_sources`
   (a source this run never read); a value the run stripped runs before a
   figure the run did not check.
4. **One source of truth per fact.** A provenance line is appended only when
   the reply does not already carry one, so a reply never shows the same line
   twice.
5. **Nothing added can be withdrawn by a filter that runs after it.**

## Where the guards were narrowed

Each of these is a step above whose arming condition was too wide, and each is
pinned by a test that fails without the narrowing:

- `_back_reminder_claim`: a sentence that *describes* a reminder is not a claim
  to have changed one (`_REMINDER_STATE`).
- `_back_expired_offers`: a past date is an offer's end date only where the
  sentence is about an offer (`_OFFER_SUBJECT`).
- `_back_check_back_promise`: a promise describing a check already scheduled is
  a state, not a new claim, and gets no second reminder.
- `_back_unverified_limits` and `_back_price_asof` both act on a price claim;
  the first appends the state and the second tags it with the date the page was
  read, and `_back_price_asof` does nothing when no page was read.
- `_back_file_cause` is not a step: it runs in the delivery path, and only
  where the reply is failing on a file, states no reason of its own, and the
  failure is not about a page.
