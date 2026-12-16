#!/bin/sh
# One command: the behaviour suite - real conversations through the front
# door, pass/fail per behaviour, judged against the known-baseline list.
cd "$(dirname "$0")/.." || exit 1
exec python3 -m evals.behaviour "$@"
