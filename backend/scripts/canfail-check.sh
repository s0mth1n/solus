#!/bin/sh
# One command: every registered pin, broken and required to go red.
#
# THE INTERPRETER IS PART OF THE ANSWER (12-17). This used to call bare
# python3. On a box where that python has no pytest, every registered test
# "does not pass on a clean tree", and the module then printed
# "3 entries, 3 could not be failed" - which reads as a stale registry and is
# the opposite of the truth. A wrapper that misreports is worse than one that
# refuses, so this one looks for an interpreter that can import pytest and
# stops if there is none.
cd "$(dirname "$0")/.." || exit 1
tried=""
for cand in "$CANFAIL_PYTHON" .venv/bin/python backend/.venv/bin/python \
            ../.venv/bin/python python3; do
    [ -n "$cand" ] || continue
    tried="$tried $cand"
    if command -v "$cand" >/dev/null 2>&1 &&
       "$cand" -c 'import pytest' >/dev/null 2>&1; then
        exec "$cand" scripts/canfail.py "$@"
    fi
done
echo "canfail-check: refusing to run - no interpreter here can import pytest." >&2
echo "  tried:$tried" >&2
echo "  a missing pytest is not a stale registry. Set CANFAIL_PYTHON to an" >&2
echo "  interpreter that has it, or install pytest for one of those." >&2
exit 2
