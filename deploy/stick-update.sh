#!/bin/sh
# Runs as root, from stick-update.service, when Stick leaves a request (which it
# does only after its owner taps the card). Nothing in the request is read: that
# it is there is the whole message. What is run is fixed by the installer.
set -u

# One function, so the installer may replace this file while it is running.
main() {
  conf="${STICK_ETC:-/etc/stick}/update.conf"
  [ -r "$conf" ] || { echo "no $conf" >&2; return 1; }
  source_dir="$(sed -n 's/^SOURCE=//p' "$conf")"
  data="$(sed -n 's/^DATADIR=//p' "$conf")"
  user="$(sed -n 's/^USER=//p' "$conf")"
  [ -n "$source_dir" ] && [ -n "$data" ] || { echo "$conf is incomplete" >&2; return 1; }

  # The data folder is the service user's, so it is written as that user: a
  # link left there cannot turn root's write onto another file.
  as_user() {
    if [ "$(id -u)" = "0" ] && id -u "$user" >/dev/null 2>&1; then
      runuser -u "$user" -- "$@"
    else
      "$@"
    fi
  }
  as_user rm -f "$data/update.request"

  log="$(mktemp)"
  if GIT_TERMINAL_PROMPT=0 git -C "$source_dir" pull --ff-only >"$log" 2>&1 \
     && bash "$source_dir/deploy/install-rust.sh" --upgrade >>"$log" 2>&1; then
    word=ok
  else
    word=failed
  fi
  cat "$log"
  { printf '%s\n' "$word"; tail -n 8 "$log"; } \
    | as_user sh -c 'cat > "$1.part" && mv -f "$1.part" "$1"' sh "$data/update.result"
  rm -f "$log"
}

main
