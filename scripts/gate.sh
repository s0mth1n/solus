#!/usr/bin/env bash
# The gate, with a ratchet: a push fails only when it introduces a red that
# was not red on the previously pushed head. The whole red set prints on
# every run, so it can only shrink.
#
#   scripts/gate.sh              run both gates
#   scripts/gate.sh --update     accept the current red set as the baseline
set -uo pipefail
cd "$(dirname "$0")/.."
BASE=scripts/known-red.txt
LOG=$(mktemp)
( cd backend && python3 -m pytest \
    tests/test_rows.py tests/test_fixes.py tests/test_core.py \
    tests/test_captest2.py tests/test_approval_turn.py \
    tests/test_reminders_memory.py tests/test_prompt_clock.py \
    tests/test_doc_render_shape.py tests/test_ask_always_answers.py \
    tests/test_lookup_routing.py tests/test_absence_claims.py \
    tests/test_lookup_asks.py tests/test_lookup_exam.py \
    tests/test_lookup_metrics.py tests/test_behaviour_checks.py \
    -n 8 --dist load -q -p no:cacheprovider ) > "$LOG" 2>&1
grep -E '^(FAILED|ERROR) ' "$LOG" | sed -E 's/^(FAILED|ERROR) //; s/ - .*//' \
  | sort -u > "$LOG.red"
tail -2 "$LOG" | head -1
echo "RED SET ($(wc -l < "$LOG.red") rows):"
sed 's/^/  /' "$LOG.red"
if [ "${1:-}" = "--update" ]; then
  cp "$LOG.red" "$BASE"
  echo "baseline updated"
  exit 0
fi
if [ ! -f "$BASE" ]; then : > "$BASE"; fi
NEW=$(comm -13 <(sort "$BASE") "$LOG.red")
if [ -n "$NEW" ]; then
  echo "NEW RED, push blocked:"
  echo "$NEW" | sed 's/^/  /'
  exit 1
fi
echo "no new red"

# --- pin check: a commit that claims to fix a REG id must carry a test that
# names it. This does not judge the pin; it makes "the fix shipped without a
# pin" impossible to do silently (a pin that does not exist cannot be red,
# which is how the REG-641 pin was lost in d2974ef while gate 1 passed).
RANGE=${PIN_RANGE:-HEAD~1..HEAD}
CLAIMED=$(git log --format=%B "$RANGE" 2>/dev/null | grep -oE 'REG-[0-9]+' \
          | sort -u)
MISSING=""
for id in $CLAIMED; do
  if ! git diff "$RANGE" -- 'backend/tests/*' 2>/dev/null \
       | grep -E '^\+' | grep -q "$id"; then
    MISSING="$MISSING $id"
  fi
done
if [ -n "$MISSING" ]; then
  echo "NO PIN for:$MISSING - the commit claims these and no test in it names them"
  exit 1
fi
[ -n "$CLAIMED" ] && echo "pins present for: $(echo $CLAIMED)"
exit 0
