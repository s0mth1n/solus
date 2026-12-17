#!/bin/sh
# One command: every registered pin, broken and required to go red.
#
# THE INTERPRETER IS PART OF THE ANSWER (12-17). This used to call bare
# python3. On a box where that python has no pytest, every registered test
# "does not pass on a clean tree", and the module then printed
# "3 entries, 3 could not be failed" - which reads as a stale registry and is
# the opposite of the truth. A wrapper that misreports is worse than one that
# refuses, so this one refuses when it has no interpreter that can import
# pytest.
cd "$(dirname "$0")/.." || exit 1
# AN OVERRIDE IS AN OVERRIDE (12-17). CANFAIL_PYTHON was the first candidate in
# the loop, so a caller who set it to a python without pytest got a silent fall
# back to another interpreter - and the refusal path could not be reached on any
# box where a later candidate had pytest, which is every box that runs the
# suite. When it is set, it is the only one tried.
if [ -n "$CANFAIL_PYTHON" ]; then
    if command -v "$CANFAIL_PYTHON" >/dev/null 2>&1 &&
       "$CANFAIL_PYTHON" -c 'import pytest' >/dev/null 2>&1; then
        exec "$CANFAIL_PYTHON" scripts/canfail.py "$@"
    fi
    echo "canfail-check: refusing to run - CANFAIL_PYTHON is set to" >&2
    echo "  $CANFAIL_PYTHON" >&2
    echo "  and that interpreter cannot import pytest. Falling back to another" >&2
    echo "  one would make the override a suggestion, so this stops here." >&2
    exit 2
fi
tried=""
for cand in .venv/bin/python backend/.venv/bin/python ../.venv/bin/python \
            python3; do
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
