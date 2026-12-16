#!/bin/sh
# One command: every registered pin, broken and required to go red.
cd "$(dirname "$0")/.." || exit 1
exec python3 scripts/canfail.py "$@"
