#!/bin/sh
# solus runner with restart-on-crash. Keys come from the environment;
# put exports in ~/.solus.env (chmod 600), never in this file.
cd "$(dirname "$0")/.." || exit 1
[ -f "$HOME/.solus.env" ] && . "$HOME/.solus.env"
[ -d .venv ] && . .venv/bin/activate
while true; do
  python -m stick config.yaml
  echo "solus exited ($?), restarting in 5s" >&2
  sleep 5
done
