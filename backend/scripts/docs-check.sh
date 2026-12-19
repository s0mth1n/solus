#!/bin/sh
# One command: every marked claim in the docs, against the tree.
cd "$(dirname "$0")/.." || exit 1
exec python3 scripts/docs_truth.py "$@"
