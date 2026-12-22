# 1.1 V45 rule_43: the likeliest reading (work in progress, 12-22)

Branch `f/1222-a-vague-order-takes-its-likeliest-reading`, cut from `1edf29b4`.
Local only: 11 PRs open, the owner's agent said keep the branch local until the
count is under 10.

## What the spec asks (specs/vision-rule_43_likeliest_reading.md)

- New `Solus._likeliest_reading(text, phrase) -> dict | None` returning
  `{"what": <name>, "why": <fact>}` only when exactly one candidate stands out:
  a single hit from `_referent_candidates(phrase)`, or the newest delivered
  file for a bare "it"/"the last one", or the single running/most recent task
  whose title shares a word with the order (reuse `_match_task`). None on zero
  or several.
- In the front path's `if _ref:` block (agent.py ~28289-28305, trace
  `referent_asked`): when the verb is not destructive and a reading exists,
  rewrite the order with the reading substituted and continue down the normal
  path instead of returning the question. Record the reading on the turn so the
  reply's first line is
  `I took '<phrase>' as <what> (<why>) - say which one you meant if not.`
  composed from the record, never a constant.
- Destructive verbs (delete/remove/send/order/pay/cancel) and zero/several
  candidates: unchanged.
- Typo-heavy orders: `_missing_referent` must return None; no spelling engine.

## Where the code is (at 1edf29b4)

- `_match_task`                      agent.py:17978
- `_referent_ask_line`               agent.py:21831
- `_referent_candidates`             agent.py:21847
- the front gate (`if _ref:`)        agent.py:~28289, trace at 28302
- `_missing_referent`                agent.py:50928
- `_referent_head_phrase`            agent.py:50943
- `_referent_words`                  agent.py:50970
- `_referent_which_line`             agent.py:51048
- `_with_a_pick`                     agent.py:51082
- `_referent_question`               agent.py:51142 (verb tests live here)

## Tests to write

`backend/tests/test_a_vague_order_takes_its_likeliest_reading.py`, on
`test_core.make_app`, one file `essay-draft.md` in the app's output folder
recorded as delivered:

1. `test_one_candidate_is_acted_on_and_named` - `handle("send me the old draft
   again")`: no `referent_asked` trace, the reply names essay-draft.md and
   carries the correction offer. Red on main: the gate asks "Which draft?".
2. `test_a_destructive_order_still_asks` - "delete the old draft" asks, nothing
   deleted.
3. `test_two_candidates_ask_with_a_pick` - two drafts, the question names both
   and carries "I'd go with".
4. `test_a_typo_heavy_order_is_not_stopped_by_the_gate` -
   `_missing_referent("remnd me tmrw at 9 to cal the dentst")` is None.

## Done when

The first test is red on main, all four pass on the branch, and VISION.md
carries `<!--claim: rule_43_likeliest_reading | code=solus/agent.py::def
_likeliest_reading( | test=tests/test_a_vague_order_takes_its_likeliest_reading.py::test_one_candidate_is_acted_on_and_named -->`,
docs-check clean.
