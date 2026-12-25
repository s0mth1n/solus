#!/bin/sh
# stick runner with restart-on-crash. Keys come from the environment;
# put exports in ~/.stick.env (chmod 600), never in this file.
cd "$(dirname "$0")/.." || exit 1
[ -f "$HOME/.stick.env" ] && . "$HOME/.stick.env"
[ -d .venv ] && . .venv/bin/activate
while true; do
  python -m stick config.yaml
  echo "stick exited ($?), restarting in 5s" >&2
  sleep 5
done
