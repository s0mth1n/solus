#!/usr/bin/env bash
# Deploy / upgrade / rollback / uninstall the single Rust `stick` binary.
#
#   sudo bash deploy/install-rust.sh --secrets /root/stick-secrets
#   sudo bash deploy/install-rust.sh --binary ./target/release/stick --upgrade
#   sudo bash deploy/install-rust.sh --rollback
#   sudo bash deploy/install-rust.sh --uninstall [--purge]
#
# The Python installer is on the python-final branch.
# Supports STICK_DRY_RUN=1 and STICK_ROOT=/tmp/test-root for offline checks.
set -euo pipefail

MODE=install
PURGE=0
SEEN_SECRETS=""
BINARY_SRC=""

while [ $# -gt 0 ]; do
  case "$1" in
    --secrets)
      [ -n "${2:-}" ] || { echo "--secrets needs a file" >&2; exit 2; }
      SEEN_SECRETS="$2"; shift 2 ;;
    --secrets=*)
      SEEN_SECRETS="${1#*=}"; shift ;;
    --binary)
      [ -n "${2:-}" ] || { echo "--binary needs a path" >&2; exit 2; }
      BINARY_SRC="$2"; shift 2 ;;
    --binary=*)
      BINARY_SRC="${1#*=}"; shift ;;
    --upgrade)   MODE=install; shift ;;
    --rollback)  MODE=rollback; shift ;;
    --uninstall) MODE=uninstall; shift ;;
    --purge)     PURGE=1; shift ;;
    *)
      printf 'install-rust: unknown option "%s". Use --secrets FILE, --binary PATH, --upgrade, --rollback, --uninstall, or --purge.\n' "$1" >&2
      exit 2 ;;
  esac
done

if [ -n "$SEEN_SECRETS" ]; then
  [ -r "$SEEN_SECRETS" ] || { echo "--secrets $SEEN_SECRETS is not readable" >&2; exit 2; }
  set -a
  # shellcheck disable=SC1090
  . "$SEEN_SECRETS"
  set +a
fi

ROOT="${STICK_ROOT:-}"
PREFIX="${ROOT}${STICK_PREFIX:-/opt/stick}"
BIN_HOME="$PREFIX/bin"
ETC="${ROOT}${STICK_ETC:-/etc/stick}"
DATA="${ROOT}${STICK_DATA:-/var/lib/stick}"
DATADIR="$DATA/data"
UNIT_DIR="${ROOT}/etc/systemd/system"
CTL_DIR="${ROOT}/usr/local/bin"
USER_NAME="${STICK_USER:-stick}"
DRY="${STICK_DRY_RUN:-0}"
MANIFEST="$ETC/install-manifest.txt"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

run() {
  if [ "$DRY" = "1" ]; then
    printf '  would run: %s\n' "$*"
    return 0
  fi
  "$@"
}

record() {
  [ "$DRY" = "1" ] && return 0
  mkdir -p "$(dirname "$MANIFEST")"
  if [ -f "$MANIFEST" ] && grep -qxF "$1" "$MANIFEST"; then
    return 0
  fi
  printf '%s\n' "$1" >> "$MANIFEST"
}

[ "$(id -u)" = "0" ] || [ "$DRY" = "1" ] || [ -n "$ROOT" ] \
  || { echo "run as root (or set STICK_DRY_RUN=1 / STICK_ROOT=...)" >&2; exit 1; }

# The keys live in stick.env, so a check of the installed config loads them, as
# the service does.
preflight() {
  (
    if [ -r "$ETC/stick.env" ]; then set -a; . "$ETC/stick.env"; set +a; fi
    "$BIN_HOME/stick" --check "$ETC/config.yaml"
  )
}

if [ "$MODE" = "uninstall" ]; then
  if [ -z "$ROOT" ] && [ "$DRY" != "1" ]; then
    systemctl stop stick 2>/dev/null || true
    systemctl disable stick 2>/dev/null || true
  fi
  if [ -z "$ROOT" ] && [ "$DRY" != "1" ]; then
    systemctl disable --now stick-update.path 2>/dev/null || true
  fi
  run rm -f "$UNIT_DIR/stick.service" "$CTL_DIR/stick-ctl" "$BIN_HOME/stick" "$BIN_HOME/stick.prev" "$UNIT_DIR/stick.service.d/browser.conf"
  run rm -f "$UNIT_DIR/stick-update.service" "$UNIT_DIR/stick-update.path" "$BIN_HOME/stick-update" "$ETC/update.conf"
  if [ "$PURGE" = "1" ]; then
    run rm -rf "$DATA" "$ETC" "$PREFIX"
    printf 'uninstalled and purged %s, %s, %s\n' "$DATA" "$ETC" "$PREFIX"
  else
    printf 'uninstalled binary and unit; kept %s and %s (pass --purge to remove)\n' "$DATA" "$ETC"
  fi
  exit 0
fi

if [ "$MODE" = "rollback" ]; then
  [ -x "$BIN_HOME/stick.prev" ] || { echo "no previous binary at $BIN_HOME/stick.prev" >&2; exit 1; }
  run mv -f "$BIN_HOME/stick.prev" "$BIN_HOME/stick"
  run preflight
  if [ -z "$ROOT" ] && [ "$DRY" != "1" ]; then
    systemctl daemon-reload
    systemctl restart stick
  fi
  printf 'rolled back to previous stick binary\n'
  exit 0
fi

# Host packages the agent needs at run time (the same set the Python installer used
# adds, minus Python itself). Without bubblewrap no shell command is confined.
if [ -z "$ROOT" ]; then
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    run apt-get update -qq
    run apt-get install -y -qq git bubblewrap util-linux ca-certificates ffmpeg tzdata apparmor sudo
  elif command -v dnf >/dev/null 2>&1; then
    run dnf install -y -q git bubblewrap util-linux ca-certificates ffmpeg tzdata sudo
  elif command -v apk >/dev/null 2>&1; then
    run apk add --no-cache git bubblewrap util-linux ca-certificates ffmpeg tzdata sudo
  else
    echo "no apt-get, dnf or apk: install git and bubblewrap, then re-run" >&2; exit 1
  fi
  # Ubuntu 24.04 blocks unprivileged user namespaces; this grants them to bwrap only.
  if [ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] \
     && [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)" = "1" ]; then
    run install -m 0644 "$REPO_ROOT/deploy/bwrap.apparmor" /etc/apparmor.d/bwrap
    run apparmor_parser -r /etc/apparmor.d/bwrap \
      || echo "the bwrap AppArmor profile did not load: shell commands will be refused" >&2
  fi
fi

# Locate or build release binary.
if [ -z "$BINARY_SRC" ]; then
  if [ "$DRY" = "1" ]; then
    BINARY_SRC="$REPO_ROOT/rust/target/release/stick"
    printf '  would build: cargo build --release --manifest-path %s/rust/Cargo.toml\n' "$REPO_ROOT"
  else
    command -v cargo >/dev/null 2>&1 || {
      echo "no cargo on this box: build with deploy/build-rust.sh elsewhere and pass --binary PATH" >&2; exit 1; }
    SHA="$(git -C "$REPO_ROOT" rev-parse --short=12 HEAD 2>/dev/null || echo dev)"
    STICK_BUILD_SHA="$SHA" cargo build --release --manifest-path "$REPO_ROOT/rust/Cargo.toml"
    BINARY_SRC="$REPO_ROOT/rust/target/release/stick"
  fi
fi

if [ "$DRY" != "1" ] && [ ! -x "$BINARY_SRC" ]; then
  echo "binary not found or not executable: $BINARY_SRC" >&2
  exit 1
fi

if [ -z "$ROOT" ] && ! id -u "$USER_NAME" >/dev/null 2>&1; then
  run useradd --system --home "$DATA" --shell /usr/sbin/nologin "$USER_NAME"
fi

run mkdir -p "$BIN_HOME" "$ETC" "$DATADIR/out" "$DATADIR/backups" "$UNIT_DIR" "$CTL_DIR"
run chmod 0700 "$DATADIR"
if [ -z "$ROOT" ]; then run chown -R "$USER_NAME:$USER_NAME" "$DATA"; fi

# First Rust binary over an existing (Python) install: stop it and keep a copy
# of the database as it was, before anything new touches it.
if [ ! -x "$BIN_HOME/stick" ] && [ -f "$DATADIR/stick.db" ]; then
  [ -n "$ROOT" ] || run systemctl stop stick || true
  KEEP="$DATADIR/backups/before-rust-$(date +%Y%m%d-%H%M%S)"
  run mkdir -p "$KEEP"
  run cp -a "$DATADIR"/stick.db* "$KEEP"/
fi

# Preserve previous binary for atomic rollback.
if [ -x "$BIN_HOME/stick" ]; then
  run cp -f "$BIN_HOME/stick" "$BIN_HOME/stick.prev"
fi
run install -m 0755 "$BINARY_SRC" "$BIN_HOME/stick.new"
run mv -f "$BIN_HOME/stick.new" "$BIN_HOME/stick"
record "$BIN_HOME/stick"

# Seed config.yaml and stick.env only if absent (never overwrite owner config/keys).
if [ ! -f "$ETC/config.yaml" ]; then
  if [ "$DRY" = "1" ]; then
    printf '  would write %s/config.yaml\n' "$ETC"
  else
    if [ -n "${STICK_TG_TOKEN:-}" ]; then TG_ON=true; else TG_ON=false; fi
    # NVIDIA goes first when there is a key for it: it is the model this build
    # was tried against.
    NIM=""
    if [ -n "${NVIDIA_API_KEY:-}" ]; then
      NIM="  - name: nvidia
    base_url: https://integrate.api.nvidia.com/v1
    api_key_env: NVIDIA_API_KEY
    model: nvidia/nemotron-3.5-super-vl-120b-a12b
    vision: true
    context: 65536
"
    fi
    cat > "$ETC/config.yaml" <<YAML
deployment: "the owner's VPS (systemd, Rust binary)"
paths:
  data: $DATADIR
telegram:
  enabled: $TG_ON
  token_env: STICK_TG_TOKEN
  allowed_users: [${STICK_TG_USER_ID:-}]
services:
  app_api: false
providers:
${NIM}  - name: openrouter-free
    base_url: https://openrouter.ai/api/v1
    api_key_env: OPENROUTER_API_KEY
    model: nvidia/nemotron-3-nano-30b-a3b:free
    context: 65536
YAML
    chmod 0640 "$ETC/config.yaml"
    [ -n "$ROOT" ] || chgrp "$USER_NAME" "$ETC/config.yaml"
    record "$ETC/config.yaml"
  fi
fi

if [ ! -f "$ETC/stick.env" ]; then
  if [ "$DRY" = "1" ]; then
    printf '  would write %s/stick.env (0600)\n' "$ETC"
  else
    install -m 0600 /dev/null "$ETC/stick.env"
    # Every setting from --secrets, then the
    # well-known keys from this shell's environment for an install without one.
    if [ -n "$SEEN_SECRETS" ]; then
      sed -n 's/^[[:space:]]*\(export[[:space:]]\+\)\?\([A-Za-z_][A-Za-z0-9_]*=.*\)$/\2/p' "$SEEN_SECRETS" \
        >> "$ETC/stick.env"
    fi
    for k in STICK_TG_TOKEN STICK_TG_ALLOWED_USERS OPENROUTER_API_KEY NVIDIA_API_KEY NVIDIA_API_KEY_2 GROQ_API_KEY ZAI_API_KEY; do
      val="$(eval "printf %s \"\${${k}:-}\"")"
      [ -n "$val" ] && ! grep -q "^${k}=" "$ETC/stick.env" && printf '%s=%s\n' "$k" "$val" >> "$ETC/stick.env"
    done
    grep -q '^STICK_REQUIRE_SANDBOX=' "$ETC/stick.env" || echo 'STICK_REQUIRE_SANDBOX=1' >> "$ETC/stick.env"
    [ -n "$ROOT" ] || chown "$USER_NAME:$USER_NAME" "$ETC/stick.env"
    record "$ETC/stick.env"
  fi
fi

# Install systemd unit and stick-ctl wrapper.
run install -m 0644 "$REPO_ROOT/deploy/stick-rust.service" "$UNIT_DIR/stick.service"
record "$UNIT_DIR/stick.service"

# A headless browser does not fit under the unit's 350 MB. Where one is
# installed and the machine has room, raise the cap for it.
TOTAL_MB="$(awk '/^MemTotal/{print int($2/1024)}' /proc/meminfo)"
if command -v chromium >/dev/null 2>&1 || command -v chromium-browser >/dev/null 2>&1 \
   || command -v google-chrome >/dev/null 2>&1; then
  if [ "${TOTAL_MB:-0}" -ge 1800 ]; then
    run mkdir -p "$UNIT_DIR/stick.service.d"
    if [ "$DRY" = "1" ]; then
      printf '  would write %s/stick.service.d/browser.conf\n' "$UNIT_DIR"
    else
      printf '[Service]\nMemoryMax=1200M\n' > "$UNIT_DIR/stick.service.d/browser.conf"
      record "$UNIT_DIR/stick.service.d/browser.conf"
    fi
  fi
else
  printf 'no Chromium found: web pages can be read but not clicked through until it is installed and this is run again\n'
fi

if [ "$DRY" = "1" ]; then
  printf '  would write %s/stick-ctl\n' "$CTL_DIR"
else
  cat > "$CTL_DIR/stick-ctl" <<CTL
#!/usr/bin/env bash
set -euo pipefail
BIN="$BIN_HOME/stick"
CFG="$ETC/config.yaml"
cmd="\${1:-help}"; shift || true
# The keys live in stick.env and the files belong to $USER_NAME, so a check
# loads the one and runs as the other, as the service does.
as_stick() {
  if [ -r "$ETC/stick.env" ]; then set -a; . "$ETC/stick.env"; set +a; fi
  if [ "\$(id -u)" = "0" ] && id -u "$USER_NAME" >/dev/null 2>&1 \\
     && command -v runuser >/dev/null 2>&1; then
    exec runuser -u "$USER_NAME" -- "\$BIN" "\$@"
  fi
  exec "\$BIN" "\$@"
}
case "\$cmd" in
  health|check|doctor|budget|backup-check|smoke|version|running-build)
    as_stick "\$cmd" "\$CFG" "\$@" ;;
  start|stop|restart|status)
    exec systemctl "\$cmd" stick ;;
  logs)
    exec journalctl -u stick -f ;;
  *)
    echo "usage: stick-ctl {health|check|doctor|budget|backup-check|smoke|version|running-build|start|stop|restart|status|logs}" >&2
    exit 2 ;;
esac
CTL
  chmod 0755 "$CTL_DIR/stick-ctl"
  record "$CTL_DIR/stick-ctl"
fi

# Updating from the chat. The service that does it runs as root, so it is set up
# only when the source folder belongs to root alone and can be built here.
only_ours() {
  [ "$(stat -c %u "$1" 2>/dev/null)" = "$(id -u)" ] && [ -z "$(find "$1" -maxdepth 0 -perm /022)" ]
}
CAN_UPDATE=1
for p in "$REPO_ROOT" "$REPO_ROOT/.git" "$REPO_ROOT/deploy" "$REPO_ROOT/deploy/install-rust.sh"; do
  only_ours "$p" || CAN_UPDATE=0
done
command -v cargo >/dev/null 2>&1 || [ -x /root/.cargo/bin/cargo ] || CAN_UPDATE=0
if [ "$DRY" = "1" ]; then
  printf '  would set up stick-update if %s is a root-owned checkout and cargo is here\n' "$REPO_ROOT"
elif [ "$CAN_UPDATE" = "1" ]; then
  install -m 0755 "$REPO_ROOT/deploy/stick-update.sh" "$BIN_HOME/stick-update"
  printf 'SOURCE=%s\nDATADIR=%s\nUSER=%s\n' "$REPO_ROOT" "$DATADIR" "$USER_NAME" > "$ETC/update.conf"
  chmod 0644 "$ETC/update.conf"
  cat > "$UNIT_DIR/stick-update.service" <<UNIT
[Unit]
Description=Update Stick from its source
After=network-online.target

[Service]
Type=oneshot
Environment=HOME=/root
Environment=PATH=/root/.cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ExecStart=$BIN_HOME/stick-update
TimeoutStartSec=5400
UNIT
  cat > "$UNIT_DIR/stick-update.path" <<UNIT
[Unit]
Description=Watch for Stick asking to be updated

[Path]
PathExists=$DATADIR/update.request
Unit=stick-update.service

[Install]
WantedBy=multi-user.target
UNIT
  for made in "$BIN_HOME/stick-update" "$ETC/update.conf" "$UNIT_DIR/stick-update.service" "$UNIT_DIR/stick-update.path"; do
    record "$made"
  done
  if [ -z "$ROOT" ]; then
    systemctl daemon-reload
    systemctl enable --now stick-update.path \
      || echo "the update watcher did not start: updating from the chat will not work" >&2
  fi
else
  rm -f "$ETC/update.conf"
  printf 'updating from the chat is off: it needs %s to be a git checkout owned by root, and cargo on this machine\n' "$REPO_ROOT"
fi

# Preflight before restarting so a broken config never replaces a live daemon.
if [ -f "$ETC/config.yaml" ] && [ "$DRY" != "1" ]; then
  preflight
fi

if [ -z "$ROOT" ] && [ "$DRY" != "1" ]; then
  systemctl daemon-reload
  systemctl enable stick
  systemctl restart stick
  # Give it a moment to open its store before asking how it is.
  sleep 5
  "$CTL_DIR/stick-ctl" health || true
fi

printf 'installed stick binary to %s/stick\n' "$BIN_HOME"
if [ -f "$ETC/config.yaml" ] && grep -q '^  allowed_users: \[\]' "$ETC/config.yaml" \
   && ! grep -q '^STICK_TG_ALLOWED_USERS=.' "$ETC/stick.env" 2>/dev/null && [ ! -f "$DATADIR/owner.json" ]; then
  printf 'No owner yet. Run "sudo stick-ctl health" for the pairing code and send it to your bot.\n'
fi
