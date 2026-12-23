#!/usr/bin/env bash
# One command from a fresh Linux VPS to a running Stick.
#
#   sudo bash deploy/install.sh --secrets /root/stick-secrets
#
# THE SECRETS GO IN A FILE, NEVER ON THE COMMAND LINE (main 12-16). systemd
# records the command line of every session scope in the journal, so
# `sudo STICK_TG_TOKEN=... bash install.sh` writes the bot token and the
# provider key into /var/log/journal in plain text, where they outlive the
# install. The file is a shell fragment, root-owned and 0600:
#
#   install -m 600 /dev/null /root/stick-secrets
#   printf 'STICK_GIT_TOKEN=%s\nSTICK_TG_TOKEN=%s\nSTICK_TG_USER_ID=%s\n' \
#       "<pat>" "<token>" "<id>" >> /root/stick-secrets
#
# The environment form is still read when it is set, because a caller may
# have it from a file already; it is not what this script tells you to type,
# and a value that arrives on the command line is called out in the log.
#
# It installs the host packages, creates the stick system user, puts the code
# in /opt/stick, builds the venv, writes /etc/stick/config.yaml and
# /etc/stick/stick.env, installs and starts the systemd unit, then runs the
# preflight and the health check. Re-running it is the update path: the code
# is refreshed, the venv topped up, config and keys left as they are, and the
# service restarted only if the preflight passes.
#
# Everything it needs comes from these environment variables (all optional,
# the ones without a value are reported as the next thing to do):
#   STICK_GIT_TOKEN    GitHub PAT, for cloning the private repo and updating
#   STICK_TG_TOKEN     the BotFather bot token
#   STICK_TG_USER_ID   the owner's numeric Telegram user id, or several
#                      comma-separated (one per account) - every id in
#                      the list is on the allowlist
#   STICK_BRANCH       branch to deploy (default main)
#   OPENROUTER_API_KEY / NVIDIA_API_KEY / NVIDIA_API_KEY_2 / GROQ_API_KEY /
#   ZAI_API_KEY        model provider keys, written to the env file
#   STICK_DRY_RUN=1    print the steps, change nothing (used by the tests)
#
# Paths are fixed and the systemd unit in deploy/stick.service assumes them:
#   /opt/stick  code + venv      /etc/stick  config.yaml + stick.env
#   /var/lib/stick  the data dir (the agent's memory, database, backups)
set -euo pipefail

# a secret on the command line is already in the journal: say so, once, and
# carry on - refusing would leave the operator with no install and the token
# still recorded
_secret_on_line() {
  printf '%s\n' "$1" | grep -qE '(STICK_[A-Z_]*(TOKEN|KEY|PAT)|OPENROUTER_API_KEY|NVIDIA_API_KEY|GROQ_API_KEY|ZAI_API_KEY)='
}
_self=$(tr '\0' ' ' < /proc/self/cmdline 2>/dev/null || true)
_parent=$(ps -o args= -p "${PPID:-0}" 2>/dev/null || true)
if _secret_on_line "$_self" || _secret_on_line "$_parent"; then
  printf 'WARNING: a secret was passed on the command line, so systemd has\n' >&2
  printf '         written it to the journal. Use --secrets FILE next time\n' >&2
  printf '         and treat that credential as recorded.\n' >&2
fi

# ONE LOOP FOR EVERY ARGUMENT (main 12-17). The refusal for an argument the
# script does not know first lived in a second loop that had no --secrets arm,
# so `--upgrade --secrets FILE` was refused by a message that listed --secrets
# as a valid option - and before that the same ordering dropped it in silence.
# Every option the script documents is an arm here, in any order.
# --secrets FILE: source a root-owned fragment instead of the environment.
MODE=install
PURGE=0
SEEN_SECRETS=""
while [ $# -gt 0 ]; do
  case "$1" in
    --secrets)
      [ -n "${2:-}" ] || { echo "--secrets needs a file: --secrets FILE" >&2; exit 2; }
      SEEN_SECRETS="$2"; shift 2 ;;
    --secrets=*)
      SEEN_SECRETS="${1#*=}"; shift ;;
    --upgrade)   MODE=install; shift ;;
    --rollback)  MODE=rollback; shift ;;
    --uninstall) MODE=uninstall; shift ;;
    --purge)     PURGE=1; shift ;;
    *)
      # AN ARGUMENT THAT IS DROPPED IS A LIE ABOUT WHAT WAS INSTALLED (main
      # 12-17): `install.sh <sha>` matched nothing, was dropped, and the install
      # deployed the branch and reported success - so an operator who named a
      # commit got the code that was already on the box and a green line saying
      # it was done. The ref is STICK_BRANCH; anything else stops the run.
      printf 'install: "%s" is not an option this script knows.\n' "$1" >&2
      printf '  Dropping it and carrying on is how an install reports success for\n' >&2
      printf '  something it never did, so this run stops here instead.\n' >&2
      printf '  The ref to deploy is an environment variable: STICK_BRANCH=<branch-or-sha>\n' >&2
      printf '  The options are --upgrade, --rollback, --uninstall, --purge\n' >&2
      printf '  and --secrets FILE. Nothing was changed.\n' >&2
      exit 2 ;;
  esac
done
if [ -n "${SEEN_SECRETS:-}" ]; then
  [ -r "$SEEN_SECRETS" ] || { echo "--secrets $SEEN_SECRETS is not readable" >&2; exit 2; }
  set -a
  # shellcheck disable=SC1090
  . "$SEEN_SECRETS"
  set +a
fi
# A SECRETS FILE OR A SHELL FROM BEFORE THE MOVE TO STICK (12-23) NAMES SOLUS_*
# SETTINGS. Each one is read under its STICK_* name unless that is set already,
# and then dropped, so /root/solus-secrets written for the old installer still
# carries his token and keys into this one.
for _v in $(env | sed -n 's/^SOLUS_\([A-Za-z0-9_]*\)=.*/\1/p'); do
  if [ -z "$(eval "printf %s \"\${STICK_${_v}+x}\"")" ]; then
    eval "export STICK_${_v}=\"\${SOLUS_${_v}}\""
  fi
  unset "SOLUS_${_v}"
done

ROOT="${STICK_ROOT:-}"          # a temp root for the tests; empty on a real host
PREFIX="${ROOT}${STICK_PREFIX:-/opt/stick}"
ETC="${ROOT}${STICK_ETC:-/etc/stick}"
DATA="${ROOT}${STICK_DATA:-/var/lib/stick}"
DATADIR="$DATA/data"            # where config.paths.data points: the db,
                                # the backups and the upgrade record live here
UNIT_DIR="${ROOT}/etc/systemd/system"
BIN_DIR="${ROOT}/usr/local/bin"
LOGROTATE_DIR="${ROOT}/etc/logrotate.d"
USER_NAME="${STICK_USER:-stick}"
SHELL_USER="${STICK_SHELL_USER_NAME:-stick-shell}"   # runs shell commands
# the branch deployed defaults to the one this script is running from, so
# running it out of a checkout installs that checkout's branch, not main
BRANCH="${STICK_BRANCH:-}"
REPO="${STICK_REPO:-https://github.com/s0mth1n/solus.git}"
DRY="${STICK_DRY_RUN:-0}"

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -z "$BRANCH" ]; then
  BRANCH=$(git -C "$SRC_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || true)
  # A DETACHED CHECKOUT HAS NO BRANCH NAME (main 12-17). `rev-parse --abbrev-ref`
  # answers the literal word HEAD there, and HEAD is not lowercase hex, so the
  # commit test below left REF_SHA empty and the run reached `git clone
  # --branch HEAD`, which dies with "Remote branch HEAD not found" and exit 128
  # before the venv exists. A gated tree is a detached merge commit and a
  # rollback leaves one behind, so the shape that most needs to install was the
  # shape that could not. The commit it is detached at is the ref to install.
  #
  # --verify IS NOT DECORATION: it makes the answer either a commit or nothing.
  # A bare `rev-parse HEAD` will echo a name it cannot resolve instead of
  # failing, which is the same class of answer as the word HEAD above.
  BRANCH="${BRANCH:-main}"
fi
# THE WORD HEAD IS NOT A BRANCH, WHOEVER SAYS IT (12-19). The fallback above
# only ran for a caller that left STICK_BRANCH unset, so a caller that passed
# its own `rev-parse --abbrev-ref HEAD` answer back - which is what every
# detached caller does, and what the rehearsal did - handed this script the
# literal word HEAD, and the run reached `git clone --branch HEAD` and died
# with "Remote branch HEAD not found", exit 128, before the venv existed. It
# cost three deploy-rehearsal tests their assertions on the 12-19 sweep. The
# word means the same thing from an explicit caller, so it is answered here,
# once, for both.
case "$BRANCH" in
  ""|HEAD) BRANCH=$(git -C "$SRC_DIR" rev-parse --verify --quiet HEAD 2>/dev/null || true) ;;
esac
BRANCH="${BRANCH:-main}"
# A COMMIT IS NOT A BRANCH (main 12-16). Every path below resolved
# "origin/$BRANCH", which does not exist for a sha, so a deploy that named a
# commit either failed at the fetch or fell back to a branch and installed its
# tip - and nobody could say which code was on the box. A hex ref of 7 or more
# characters is treated as a commit: fetched as itself, checked out detached,
# and verified against HEAD before anything is started.
REF_SHA=""
case "$BRANCH" in
  *[!0-9a-f]*) : ;;
  *) [ ${#BRANCH} -ge 7 ] && REF_SHA="$BRANCH" ;;
esac

say()  { printf '\n== %s\n' "$*"; }

# Health output is diagnostic, not the deploy result. If a pipe reader leaves,
# ignore SIGPIPE only for this write; then silence later stdout so reporting
# cannot change the health verdict or trip errexit.
health_report() {
  if ! ( trap '' PIPE; printf '%s\n' "$1" 2>/dev/null ); then
    exec >/dev/null
  fi
}

# A HEALTH CHECK TAKEN ONCE CANNOT TELL A SERVICE THAT WORKS FROM ONE THAT
# WEDGES (main 12-16). Four deploys tonight passed every check and then failed
# on his box; the last one booted, printed its line, satisfied systemd and
# health, and stopped answering two minutes later because one Telegram read
# hung with no deadline. So the install waits and asks again.
#   STICK_SOAK_SECONDS  how long to wait before the second read (default 120)
# A SHORT ENVIRONMENT IS NOT A BROKEN BUILD (main 12-16): a venv thirty
# packages short does not fail loudly, it makes every import that needs one of
# them fail as a test, and a box with a short environment was read as a box
# with broken code. This asks the venv it just built whether it has what
# requirements.txt declares and says it in his terms - how many of how many,
# and which - before anything on this box reports a result. A guard, not a
# resolver: it installs nothing.
#
# ONLY A REAL VENV IS JUDGED: a test root symlinks the system python into
# venv/bin and installs nothing, and calling that a short environment would
# fail every test root for a condition it is not. pyvenv.cfg is the file a
# venv made by python -m venv always has and a symlink does not.
env_guard() {
  _prefix=$1
  _req=$2
  if [ ! -f "$_prefix/venv/pyvenv.cfg" ]; then
    printf '  environment: not judged (no pyvenv.cfg: this is a test root, not a built venv)\n'
    return 0
  fi
  _dep_rc=0
  _dep_said=$(cd "$_prefix/backend" && "$_prefix/venv/bin/python" -m stick.envcheck \
      "$_req" 2>&1) || _dep_rc=$?
  if [ "$_dep_rc" -ne 0 ]; then
    printf '\ninstall: %s\n' "$_dep_said"
    return "$_dep_rc"
  fi
  printf '  environment: every declared package is present\n'
  return 0
}

soak_check() {
  soak="${STICK_SOAK_SECONDS:-120}"
  if [ "$soak" -le 0 ] 2>/dev/null; then
    printf '  soak skipped (STICK_SOAK_SECONDS=%s)\n' "$soak"
    return 0
  fi
  printf '  watching the pulse for up to %ss: answering once is not the same as\n' "$soak"
  printf '  still answering\n'
  # A FIXED SLEEP IS A CORE HELD FOR TWO MINUTES (main 12-17): this box has one
  # core and the agent he talks to is running on it. What the soak is really
  # waiting for is a pulse that is still moving, not the passage of time, so it
  # watches the pulse and returns as soon as it has moved twice - bounded by the
  # same ceiling, so a wedged box still ends this step. Two fresh reads five
  # seconds apart, because one fresh read is a pulse that happened to be fresh
  # when we looked.
  _waited=0; _fresh=0
  while [ "$_waited" -lt "$soak" ]; do
    # CLOSE THE INSTALL LOCK IN EVERY CHILD THAT OUTLIVES US (12-17). fd 9 is the
    # flock that says "one install at a time"; a plain child inherits it, and a
    # SIGKILLed install then leaves that child holding the lock, so the next run
    # is told "another install is running on this box" about an install that is
    # dead. Measured on wayset-gpu: the holder was this sleep.
    ( exec 9>&- ; sleep 5 )
    _waited=$((_waited + 5))
    if [ -x /usr/local/bin/stick-health.sh ]; then
      _age=$( /usr/local/bin/stick-health.sh 2>/dev/null | head -1 \
              | awk '{print $4}' | cut -d. -f1 )
      case "${_age:-}" in
        ''|*[!0-9]*) _fresh=0 ;;
        *) if [ "$_age" -lt 30 ]; then _fresh=$((_fresh + 1)); else _fresh=0; fi ;;
      esac
      if [ "$_fresh" -ge 2 ]; then
        printf '  the pulse moved twice within %ss: it is still answering\n' "$_waited"
        break
      fi
    else
      _fresh=$((_fresh + 1))
      [ "$_fresh" -ge 2 ] && break
    fi
  done
  _pid=$(cat "$DATADIR/stick.pid" 2>/dev/null || echo "")
  if [ -z "$_pid" ] || ! kill -0 "$_pid" 2>/dev/null; then
    printf '\ninstall: it is gone %ss after it started (pid %s).\n' \
      "$soak" "${_pid:-?}"
    if [ -n "$startlog" ]; then
      printf 'Last lines of %s:\n\n' "$startlog"
      tail -20 "$startlog" 2>/dev/null || true
    else
      printf 'See: journalctl -u stick -n 40\n'
    fi
    return 1
  fi
  # THE SECOND READ HAS ITS OWN DEADLINE (main 12-16): a wedged service is
  # exactly one whose health call does not come back, and an installer that
  # waits forever has not caught it, it has joined it. The bound is this
  # shell's own, not timeout(1): a deadline that only works when coreutils
  # happens to be on PATH is not a deadline.
  _ht="${STICK_SOAK_HEALTH_TIMEOUT:-60}"
  # AND THE WHOLE GROUP, NOT JUST THE PROCESS (main 12-16): killing the
  # health call leaves whatever it spawned running, which on a wedged box is
  # the thing that matters. The read runs in its own process group (job
  # control in this subshell, no external tool needed) and the deadline kills
  # the group.
  _rc=0
  set -m
  _hout=$(mktemp)
  ( exec 9>&- ; cd "$PREFIX/backend" && exec "$PREFIX/venv/bin/python" -m stick \
      --health "$ETC/config.yaml" ) > "$_hout" 2>&1 &
  _hp=$!
  set +m
  # the killer is its own group too, so the sleep it is sitting in dies with
  # it instead of outliving the install and holding the caller's pipe open
  set -m
  ( exec 9>&- ; sleep "$_ht" 2>/dev/null
    kill -9 -- "-$_hp" 2>/dev/null || kill -9 "$_hp" 2>/dev/null ) &
  _killer=$!
  set +m
  wait "$_hp" 2>/dev/null || _rc=$?
  # and once more when it did answer, so nothing it left behind survives
  kill -9 -- "-$_hp" 2>/dev/null || true
  kill -9 -- "-$_killer" 2>/dev/null || kill "$_killer" 2>/dev/null || true
  # A NON-ZERO SECOND READ IS NOT ALWAYS A WEDGE (12-17). --health exits
  # non-zero for a token Telegram rejects and for a network hiccup, so judging
  # the soak on the exit code alone failed an install whose agent was up with
  # its store open, for a reason that has nothing to do with the box. The
  # wedge case - the call never answered - is still caught, because a call
  # that never answered leaves no "process: up" and no "store: opens" behind.
  if [ "$_rc" != "0" ] \
      && grep -q 'process:   up' "$_hout" 2>/dev/null \
      && grep -q 'store:     opens' "$_hout" 2>/dev/null; then
    printf '  still answering %ss after it started (up, store open, no channel: not a wedge)\n' "$_waited"
    rm -f "$_hout"
    return 0
  fi
  rm -f "$_hout"
  if [ "$_rc" != "0" ]; then
    printf '\ninstall: it answered at boot and not %ss later (health deadline %ss), so it has wedged.\n' \
      "$_waited" "$_ht"
    if [ -n "$startlog" ]; then
      printf 'Last lines of %s:\n\n' "$startlog"
      tail -20 "$startlog" 2>/dev/null || true
    else
      printf 'See: journalctl -u stick -n 40\n'
    fi
    return 1
  fi
  printf '  still answering %ss after it started\n' "$_waited"
  return 0
}

# after an upgrade, the migration that just ran took a backup; the rollback
# needs its path, so it goes into the record the upgrade wrote
record_migration_backup() {
  [ -f "$DATADIR/.previous-version" ] || return 0
  newest=$(ls -t "$DATADIR"/backups/pre-migration-*.db 2>/dev/null | head -1 || true)
  [ -n "$newest" ] || return 0
  "$(stick_py)" - "$DATADIR" "$newest" <<'PYEOF'
import json, os, sys
data, backup = sys.argv[1], sys.argv[2]
path = os.path.join(data, ".previous-version")
try:
    with open(path) as f:
        rec = json.load(f)
except (OSError, ValueError):
    sys.exit(0)
if not rec.get("backup"):
    rec["backup"] = backup
    with open(path, "w") as f:
        json.dump(rec, f, indent=2)
    print("  pre-migration backup recorded for a rollback:", backup)
PYEOF
}

# the interpreter that can import this package: the venv when it exists (an
# upgrade), plain python3 before the venv is built (a first install)
stick_py() {
  if [ -x "$PREFIX/venv/bin/python" ]; then echo "$PREFIX/venv/bin/python"
  else echo python3; fi
}

#: the build the RUNNING process reports, and what asking it returned
#: (see the capture below). RUNNING_ASK: 0 answered, 3 the app API did not
#: answer, 4 the box's config turns the app API off so it cannot be asked,
#: 5 the process's own boot record answered instead. 3 and 4 restart unless
#: the record can answer: see must_restart_for_build.
RUNNING_BUILD=""
RUNNING_ASK=0

disk_sha() {
  git -C "$PREFIX" rev-parse HEAD 2>/dev/null || true
}

# IS THE PROCESS RUNNING THE CODE ON DISK? (main 12-18). The question a no-op
# has to answer, and the one the files cannot answer about themselves. The app
# API's /v1/health carries the build the running process loaded, so it is asked
# of the process and compared with the commit on disk, by prefix: buildinfo
# reports an abbreviated sha and the length of that abbreviation is git's
# choice, not ours.
running_is_disk() {
  [ -n "$RUNNING_BUILD" ] || return 1
  _disk=$(disk_sha)
  [ -n "$_disk" ] || return 1
  case "$_disk" in
    "$RUNNING_BUILD"*) return 0 ;;
  esac
  return 1
}

# IS A RESTART OWED FOR THE BUILD? Only when the process was asked and its
# answer is not the code on disk. A box that turns the app API off (exit 4)
#: services.app_api as the box's config states it (true/false/empty)
config_says_app_api() {
  awk '/^[[:space:]]*app_api:/{print $2; exit}' "$ETC/config.yaml" 2>/dev/null \
    || true
}

config_says_app_port() {
  _p=$(awk '/^[[:space:]]*app_port:/{print $2; exit}' \
    "$ETC/config.yaml" 2>/dev/null || true)
  printf '%s' "${_p:-8787}"
}

# THE RUNNING PROCESS'S BUILD, ASKED OVER ITS OWN API (main 12-18).
#
# Not through `-m stick --running-build`: that would import the code on disk,
# and on the deploy that first carries this change the disk code is the version
# that has never heard of the flag - its __main__ falls through to starting the
# agent, which is a second process on one data dir in the middle of an install.
# The ask therefore imports nothing: it reads the port and the bearer token and
# GETs /v1/health, which the running process answers out of its own buildinfo.
#
# Exit: 0 with the build on stdout; 3 when the API is on and nothing answered
# (a fault, and the caller restarts); 4 when the config turns the app API off,
# so the process cannot be asked by design.
running_build_asked() {
  if [ "$(config_says_app_api)" != "true" ]; then
    return 4
  fi
  _rb_tok=$(cat "$DATADIR/app_token" 2>/dev/null || true)
  [ -n "$_rb_tok" ] || return 3
  _rb_out=$(python3 - "$(config_says_app_port)" "$_rb_tok" 2>/dev/null <<'RBASK'
import json, sys, urllib.request
port, tok = sys.argv[1], sys.argv[2]
req = urllib.request.Request(
    "http://127.0.0.1:%s/v1/health" % port,
    headers={"Authorization": "Bearer " + tok})
with urllib.request.urlopen(req, timeout=5) as r:
    print(json.loads(r.read().decode("utf-8", "replace") or "{}")
          .get("build") or "")
RBASK
  ) || return 3
  [ -n "$_rb_out" ] || return 3
  printf '%s' "$_rb_out"
}

# THE SAME ANSWER WHEN THE API CANNOT BE ASKED (main 12-19).
#
# The install's own default config turns the app API off (services.app_api:
# false), so on a default box the question "is the process on this code?" had
# exactly one answer available: restart. Measured on the upgrade row: a second
# upgrade with nothing changed restarted the agent a third time while printing
# "already current" two lines above, and every re-run of a working box did the
# same - the operator's reason for re-running it is usually that the agent is
# not answering, and it interrupted the agent again.
#
# So the process writes its own answer at boot, beside stick.pid: the build it
# loaded, its pid, and the kernel's start time for that pid (runningbuild.py).
# This reads that line and takes it only when /proc still shows the pid as that
# same process - same start time, so a pid the kernel has since handed to
# another process is not mistaken for the one that wrote the record, and a
# record left by a process that has died is not evidence about anything running
# now. Nothing here asks git what is on disk: the record says what the process
# loaded, and running_is_disk compares that with the commit.
running_build_recorded() {
  _rec="$DATADIR/.running-build"
  [ -f "$_rec" ] || return 3
  read -r _rb_build _rb_pid _rb_ticks < "$_rec" 2>/dev/null || return 3
  [ -n "$_rb_build" ] && [ -n "$_rb_pid" ] && [ -n "$_rb_ticks" ] || return 3
  [ -d "/proc/$_rb_pid" ] || return 3
  # field 22 of /proc/<pid>/stat, after the comm in parentheses, which may
  # itself hold a ')' - so the strip is anchored on the last one
  _rb_now=$(awk '{ sub(/.*\) /, ""); print $20 }' "/proc/$_rb_pid/stat" 2>/dev/null)
  [ -n "$_rb_now" ] && [ "$_rb_now" = "$_rb_ticks" ] || return 3
  printf '%s' "$_rb_build"
}

# A NEEDLESS RESTART IS CHEAPER THAN A GREEN RESULT OVER A STALE PROCESS
# (main 12-18, decided). So the rule is: restart unless the process is PROVEN to
# be on this code. Asked and matching is a no-op, and so is the process's own
# boot record when /proc shows that same process still running (12-19: see
# running_build_recorded - without it the install's own default config, which
# turns the app API off, left no route to the process and a re-run restarted a
# working agent every time). Asked and different is a restart, and so is every
# way the question cannot be put - no token, nothing listening, no record, a
# record whose process is gone - because none of them make the files evidence
# about the process, and the cost of being wrong is a fix that looks deployed
# and is not. There is no box where a restart is impossible: the rehearsal and
# dry-run paths exit before this decision, and the real path has already
# required systemd.
must_restart_for_build() {
  running_is_disk && return 1
  return 0
}

# Why the code on disk is not what is running, in the words that fit the case.
say_not_this_code() {
  _disk=$(disk_sha)
  if [ "${RUNNING_ASK:-0}" = "0" ] && [ -n "$RUNNING_BUILD" ]; then
    printf '  the code on disk is %s but the running process reports %s\n' \
      "${_disk:0:12}" "$RUNNING_BUILD"
  elif [ "${RUNNING_ASK:-0}" = "5" ] && [ -n "$RUNNING_BUILD" ]; then
    printf '  the process wrote at its boot that it is on %s, and the code on\n' \
      "$RUNNING_BUILD"
    printf '  disk is %s\n' "${_disk:0:12}"
  elif [ "${RUNNING_ASK:-0}" = "4" ]; then
    printf '  the app API is off in %s, so the running process could not be\n' \
      "$ETC/config.yaml"
    printf '  asked which build it is running\n'
  else
    printf '  the app API did not answer, so the running process could not be\n'
    printf '  asked which build it is running\n'
  fi
}

# Says why a restart is happening when the reason is the process rather than
# the files, and says nothing when the code is what is running. A green result
# over a stale process is the failure this exists to stop.
why_restart() {
  [ "${CODE_CURRENT:-0}" = "1" ] || return 0
  must_restart_for_build || return 0
  say_not_this_code
  printf '  so it is restarted rather than assumed to be on this code\n'
}
CURRENT_STEP=""
CURRENT_WHAT=""
step() {
  CURRENT_STEP="$1"
  CURRENT_WHAT="$2"
  printf '[%s] %s\n' "$1" "$2"
}

# What this install created, one entry per line, written as each thing is made.
# Uninstall reads it and removes exactly those, instead of guessing at a list
# and leaving the rest behind. Entries: a path, `user:<name>`, `group:<name>`,
# `fstab:<line>`, `logrotate:<file>`.
MANIFEST="$ETC/install-manifest.txt"
record() {
  [ "$DRY" = "1" ] && return 0
  mkdir -p "$(dirname "$MANIFEST")" 2>/dev/null || true
  if [ -f "$MANIFEST" ] && grep -qxF "$1" "$MANIFEST" 2>/dev/null; then
    return 0
  fi
  printf '%s\n' "$1" >> "$MANIFEST" 2>/dev/null || true
}
run()  {
  if [ "$DRY" = "1" ]; then printf '  would run: %s\n' "$*"; return 0; fi
  "$@"
}

# A manifest that names only the first three things an install made reads like
# a finished install to whoever finds it. The first line says which it is, and
# it is rewritten as each run starts and as the last step finishes: a stopped
# install must not look like a done one.
INCOMPLETE="# incomplete: this install stopped before its last step"
COMPLETE="# complete: this install reached its last step"
# WHAT THE PREVIOUS RUN LEFT, read before this one writes its own first line. A
# tree that does not match its commit is ours to heal only when the last run was
# the thing that stopped half-way; otherwise the difference may be an operator's
# own edit, and overwriting it silently is not ours to do.
PREVIOUS_INCOMPLETE=0
if [ -f "$MANIFEST" ] && grep -qxF "$INCOMPLETE" "$MANIFEST" 2>/dev/null; then
  PREVIOUS_INCOMPLETE=1
fi
mark() {
  [ "$DRY" = "1" ] && return 0
  mkdir -p "$(dirname "$MANIFEST")" 2>/dev/null || true
  [ -f "$MANIFEST" ] || : > "$MANIFEST"
  {
    printf '%s\n' "$1"
    grep -vxF "$INCOMPLETE" "$MANIFEST" 2>/dev/null | grep -vxF "$COMPLETE"
  } > "$MANIFEST.tmp" 2>/dev/null || true
  mv "$MANIFEST.tmp" "$MANIFEST" 2>/dev/null || true
}
mark_incomplete() { mark "$INCOMPLETE"; }
mark_complete()   { mark "$COMPLETE"; }

# When a step dies, set -e exits with pip's or git's own words and nothing
# else: "from versions: none" reads like the package does not exist, and an
# operator is left guessing whether the box is half installed. Say which step,
# say it did not finish, and say that running it again continues.
unfinished() {
  # CALLED BY THE TRAP, AND BY A BRANCH THAT WOULD OTHERWISE exit (main 12-16):
  # `exit 1` does not run an ERR trap, so a step that checked a status itself
  # and exited skipped this function entirely and none of these lines were
  # printed. A caller passes its own status and its own failing command.
  rc=${1:-$?}
  _cmd=${2:-${BASH_COMMAND:-}}
  printf '\ninstall: it did NOT finish.\n' >&2
  printf '  It stopped at step %s (%s), exit code %s.\n' \
    "${CURRENT_STEP:-?}" "${CURRENT_WHAT:-before the first step}" "$rc" >&2
  # WHAT ACTUALLY FAILED, not only where (main 12-16): a step that exits on a
  # pipeline's status prints nothing of its own, so the last command bash ran
  # is the only thing that says why.
  if [ -n "$_cmd" ]; then
    printf '  The command that failed: %s\n' "$(printf '%s' "$_cmd" | cut -c1-200)" >&2
  fi
  printf '  Nothing after that step ran, so this box is not ready to use yet.\n' >&2
  printf '  Fix what is printed above, then run this same command again: the\n' >&2
  printf '  code, the venv and his data are kept, and it continues from there.\n' >&2
  mark_incomplete
}
trap unfinished ERR

die() {
  printf 'install: %s\n' "$*" >&2
  printf '  That is step %s (%s). Fix it and run this command again: it\n' \
    "${CURRENT_STEP:-?}" "${CURRENT_WHAT:-before the first step}" >&2
  printf '  continues from there.\n' >&2
  mark_incomplete
  exit 1
}

# A FAILED SANDBOX PROOF IS A FAILED INSTALL (main 12-18). The install used to
# print "the shell is unusable" and then exit 0, so a deploy that left every
# command refused read as a success. The service is installed and running by
# the time this is reached, so the failure is stated at the end and the exit
# code carries it.
finish() {
  if [ "${1:-0}" = "0" ] && [ "${SANDBOX_UNPROVEN:-0}" = "1" ]; then
    printf '\ninstall: FAILED the sandbox proof: a shell command and a background\n' >&2
    printf 'job are both refused on this box until it is fixed. Everything else\n' >&2
    printf 'is installed and the service is running.\n' >&2
    exit 1
  fi
  exit "${1:-0}"
}

# one command, four things it can do. Everything else (data, config) is
# left alone by all of them unless --purge says otherwise. The arguments were
# parsed once, at the top of this script.

# ---------------------------------------------------------------- 0. checks
# a dry run changes nothing, so it needs no root
[ "$(id -u)" = "0" ] || [ "$DRY" = "1" ] || [ -n "$ROOT" ] \
  || die "run as root: sudo STICK_GIT_TOKEN=... bash $0"

# uninstall: the unit and the code go, his data and config stay unless
# --purge. Never touches the data directory without the flag.
if [ "$MODE" = "uninstall" ]; then
  say "Stick uninstall"
  if [ "$DRY" = "1" ]; then
    printf '  would stop and disable stick, remove the unit, %s\n' "$PREFIX"
    if [ "${PURGE:-0}" = "1" ]; then
      printf '  would also remove %s and %s (--purge)\n' "$DATA" "$ETC"
    else
      printf '  would keep %s and %s (his data and config)\n' "$DATA" "$ETC"
    fi
    exit 0
  fi
  systemctl stop stick 2>/dev/null || true
  systemctl disable stick 2>/dev/null || true
  manifest="$ETC/install-manifest.txt"
  removed=""
  if [ -f "$manifest" ]; then
    while IFS= read -r entry; do
      case "$entry" in
        "") continue ;;
        "#"*) continue ;;
        user:*)
          u="${entry#user:}"
          if id -u "$u" >/dev/null 2>&1; then
            userdel "$u" 2>/dev/null && removed="$removed user $u"
          fi ;;
        group:*)
          g="${entry#group:}"
          if getent group "$g" >/dev/null 2>&1; then
            groupdel "$g" 2>/dev/null && removed="$removed group $g"
          fi ;;
        fstab:*)
          line="${entry#fstab:}"
          if [ -f "$fstab" ] && grep -q "^$line " "$fstab"; then
            grep -v "^$line " "$fstab" > "$fstab.tmp" && mv "$fstab.tmp" "$fstab"
            removed="$removed fstab-line $line"
          fi ;;
        logrotate:*)
          f="${entry#logrotate:}"
          [ -e "$f" ] && rm -f "$f" && removed="$removed $f" ;;
        *)
          if [ -e "$entry" ]; then
            rm -rf "$entry" && removed="$removed $entry"
          fi ;;
      esac
    done < "$manifest"
  else
    # an install from before the manifest: the paths the doc names, and say so
    printf '  no install manifest: removing the paths this script has always made\n'
    rm -f "$UNIT_DIR/stick.service" "$BIN_DIR/stick-ctl" \
      "$LOGROTATE_DIR/stick" 2>/dev/null || true
    rm -rf "$PREFIX"
    removed=" unit, stick-ctl, the code"
  fi
  systemctl daemon-reload 2>/dev/null || true
  if grep -qxF "$INCOMPLETE" "$manifest" 2>/dev/null; then
    printf '  note: that install stopped before its last step. What is removed\n'
    printf '  above is what it recorded; anything it made after that is not in\n'
    printf '  the manifest, and this uninstall does not know about it.\n'
  fi
  printf '  removed:%s\n' "${removed:- nothing (it was already gone)}"
  kept=""
  if [ "${PURGE:-0}" = "1" ]; then
    rm -rf "$DATA" "$ETC"
    printf '  removed: %s and %s (--purge)\n' "$DATA" "$ETC"
  else
    [ -d "$DATA" ] && kept="$kept $DATA"
    [ -d "$ETC" ] && kept="$kept $ETC"
    printf '  kept:%s (his data and config; --purge removes them too)\n' "$kept"
  fi
  printf '  nothing else was touched: everything above is a path this install made\n'
  exit 0
fi

# rollback: back to the version the last upgrade replaced, with its data
if [ "$MODE" = "rollback" ]; then
  say "Stick rollback"
  prev="$DATADIR/.previous-version"
  [ -f "$prev" ] || die "no previous version recorded at $prev: nothing to roll back to (it is written by an upgrade)"
  py=$(stick_py)
  rev=$("$py" -c 'import json,sys;print(json.load(open(sys.argv[1])).get("revision",""))' "$prev")
  was=$("$py" -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("version","?"),"("+d.get("build","?")+")")' "$prev")
  now=$("$py" -c 'import sys;sys.path.insert(0,sys.argv[1]);from stick import releases;i=releases.info();print(i["version"],"("+i["build"]+")")' "$PREFIX/backend" 2>/dev/null || echo "?")
  [ -n "$rev" ] || die "$prev has no revision recorded"
  # A VERSION FROM BEFORE THE MOVE TO STICK CANNOT COME BACK (12-23). It was
  # written for /opt/solus, the solus user and SOLUS_* settings, which the move
  # renamed; put back here it would start against paths that are gone. The
  # unit file is the mark: the moved layout ships deploy/stick.service.
  if ! git -C "$PREFIX" cat-file -e "$rev:deploy/stick.service" 2>/dev/null; then
    die "$was is from before the move to Stick, so it cannot be rolled back to: its code expects /opt/solus and the solus user, which this box no longer has. Nothing was changed. To run the old version again, restore the copy of /opt/solus, /etc/solus and /var/lib/solus taken before the upgrade."
  fi
  printf '  now %s, going back to %s\n' "$now" "$was"
  if [ "$DRY" = "1" ]; then
    printf '  would restore the data if the schema moved, then check out %s\n' "$rev"
    exit 0
  fi
  # the data first: an older build cannot read a newer schema, and would
  # refuse to open rather than mangle it
  plan=$(PYTHONPATH="$PREFIX/backend" "$py" -c '
import json, sys
sys.path.insert(0, sys.argv[1])
from stick import upgrade
print(json.dumps(upgrade.rollback_plan(sys.argv[2])))' "$PREFIX/backend" "$DATADIR")
  action=$("$py" -c 'import json,sys;print(json.loads(sys.argv[1])["action"])' "$plan")
  reason=$("$py" -c 'import json,sys;print(json.loads(sys.argv[1])["reason"])' "$plan")
  backup=$("$py" -c 'import json,sys;print(json.loads(sys.argv[1]).get("backup",""))' "$plan")
  printf '  data: %s\n' "$reason"
  if [ "$action" = "restore" ]; then
    [ -n "$backup" ] && [ -f "$backup" ] \
      || die "the data is newer than $was and no pre-migration backup was recorded; restore one by hand before rolling back"
    PYTHONPATH="$PREFIX/backend" "$py" -c '
import sys
sys.path.insert(0, sys.argv[1])
from stick import upgrade
print("  restored", upgrade.restore(sys.argv[2], sys.argv[3]))' \
      "$PREFIX/backend" "$backup" "$DATADIR"
  fi
  run git -C "$PREFIX" checkout --quiet -f "$rev"
  if [ "${STICK_TEST_FAST:-0}" = "1" ]; then
    printf '  test run: pip skipped\n'
  else
    run "$PREFIX/venv/bin/pip" install --quiet --retries 10 --timeout 120 -r "$PREFIX/backend/requirements.txt"
  fi
  # THE UNIT IS PART OF THE INSTALL (main 12-16). The code went back but the
  # unit on disk stayed the new one, which carried CAP_SETUID and CAP_SETGID
  # for a prefix the old code does not build: bwrap then refused to start and
  # the service died on a box that had just been rolled back. A rollback that
  # leaves the box unable to start is worse than no rollback.
  if [ -f "$PREFIX/deploy/stick.service" ] && [ -d "$UNIT_DIR" ]; then
    run install -m 0644 "$PREFIX/deploy/stick.service" "$UNIT_DIR/stick.service"
    printf '  the unit file went back with the code\n'
  fi
  rm -f "$DATADIR/.previous-version"
  if [ "${STICK_NO_SYSTEMD:-0}" = "1" ]; then
    # a rehearsal box has no systemd: stop the running instance and start the
    # old code the way the unit would, so a rollback can be exercised here
    old_pid=$(cat "$DATADIR/stick.pid" 2>/dev/null || true)
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
      kill -TERM "$old_pid" 2>/dev/null || true
      for _ in $(seq 1 60); do
        kill -0 "$old_pid" 2>/dev/null || break
        sleep 0.5
      done
    fi
    printf '  rehearsal: starting the old code here, not by systemd\n'
    startlog="$DATA/install-start.log"
    : > "$startlog"
    # the same detach as the rehearsal start: -f, so the rollback leaves no
    # installer process behind holding the install lock
    ( exec 9>&- ; cd "$PREFIX/backend" && setsid -f "$PREFIX/venv/bin/python" \
        -m stick "$ETC/config.yaml" >> "$startlog" 2>&1 ) || true
    up=0
    for _ in $(seq 1 120); do
      if grep -q 'stick up' "$startlog" 2>/dev/null; then up=1; break; fi
      sleep 0.5
    done
    [ "$up" = "1" ] || { printf '\ninstall: the old code never reached "stick up"\n'; tail -20 "$startlog"; exit 1; }
    printf '  stick up on the old code (pid %s)\n' "$(cat "$DATADIR/stick.pid" 2>/dev/null || echo '?')"
  else
    run systemctl daemon-reload
    run systemctl restart stick
  fi
  printf '  rolled back to %s; config and keys were not touched\n' "$was"
  exit 0
fi

# ONE INSTALL AT A TIME (main 12-16): two runs on one box fought over the apt
# and dpkg locks and one died halfway. A lock of our own says which it is, in
# words, instead of letting the package manager's error be the explanation.
if [ "$DRY" != "1" ]; then
  LOCKFILE="${ROOT}/var/lock/stick-install.lock"
  mkdir -p "$(dirname "$LOCKFILE")" 2>/dev/null || true
  exec 9>"$LOCKFILE" || true
  if ! flock -n 9; then
    printf 'install: another install is running on this box (%s is held).\n' \
      "$LOCKFILE" >&2
    printf '  Nothing was changed. Wait for it to finish, then run this again.\n' >&2
    exit 1
  fi
fi

# ------------------------------------------ 0. an install from before Stick
# THE PROJECT WAS CALLED SOLUS UNTIL 12-22. A box installed before then has
# /opt/solus, /etc/solus, /var/lib/solus, the solus and solus-shell users, the
# solus unit, solus-ctl and SOLUS_* names in its env file. This moves all of it
# to the Stick names once, before anything else reads a path, and keeps his
# data, keys and config as they are apart from the names. It runs only when the
# old layout is there and the new one is not; with both, it stops and says so
# rather than choosing. After it, the old code cannot be put back with a
# rollback: the paths it was written for are gone.
OLD_PREFIX="${ROOT}/opt/solus"
OLD_ETC="${ROOT}/etc/solus"
OLD_DATA="${ROOT}/var/lib/solus"
OLD_WORK="${ROOT}/var/lib/solus-work"
NEW_WORK="${ROOT}/var/lib/stick-work"
_old_there=0
for _d in "$OLD_PREFIX" "$OLD_ETC" "$OLD_DATA"; do [ -e "$_d" ] && _old_there=1; done
if [ "$_old_there" = "1" ]; then
  _new_there=0
  for _d in "$PREFIX" "$ETC" "$DATA"; do [ -e "$_d" ] && _new_there=1; done
  if [ "$_new_there" = "1" ]; then
    printf 'install: both the old solus layout and the new stick one are on this box\n' >&2
    printf '  (%s and %s). Nothing was moved or changed. Move the one you no longer\n' "$OLD_PREFIX" "$PREFIX" >&2
    printf '  want out of the way, then run this again.\n' >&2
    exit 1
  fi
  say "moving the solus install to the Stick names"
  if [ "$DRY" = "1" ]; then
    printf '  would stop the solus unit and move %s, %s and %s\n' "$OLD_PREFIX" "$OLD_ETC" "$OLD_DATA"
  else
    if [ "${STICK_NO_SYSTEMD:-0}" != "1" ] && [ -z "$ROOT" ]; then
      systemctl stop solus 2>/dev/null || true
      systemctl disable solus 2>/dev/null || true
    fi
    # a process from the old layout still running would keep writing to the
    # old paths while they move: the pid it left says which one
    _oldpid=$(cat "$OLD_DATA/data/solus.pid" 2>/dev/null || true)
    if [ -n "$_oldpid" ] && kill -0 "$_oldpid" 2>/dev/null \
        && grep -qa solus "/proc/$_oldpid/cmdline" 2>/dev/null; then
      kill "$_oldpid" 2>/dev/null || true
      for _i in $(seq 1 50); do kill -0 "$_oldpid" 2>/dev/null || break; sleep 0.2; done
    fi
    mkdir -p "$(dirname "$PREFIX")" "$(dirname "$ETC")" "$(dirname "$DATA")"
    [ -e "$OLD_PREFIX" ] && mv "$OLD_PREFIX" "$PREFIX"
    [ -e "$OLD_ETC" ] && mv "$OLD_ETC" "$ETC"
    [ -e "$OLD_DATA" ] && mv "$OLD_DATA" "$DATA"
    [ -e "$OLD_WORK" ] && [ ! -e "$NEW_WORK" ] && mv "$OLD_WORK" "$NEW_WORK"
    # a venv records its own path in every script it holds (pip's first line
    # names /opt/solus/venv/bin/python), so a moved one is rebuilt, not reused
    rm -rf "$PREFIX/venv"
    if [ -f "$ETC/solus.env" ]; then
      sed -e 's/^SOLUS_/STICK_/' -e 's/^export SOLUS_/export STICK_/' \
        -e 's#/etc/solus#/etc/stick#g; s#/opt/solus#/opt/stick#g; s#/var/lib/solus#/var/lib/stick#g' \
        "$ETC/solus.env" > "$ETC/stick.env.moving"
      chmod --reference="$ETC/solus.env" "$ETC/stick.env.moving" 2>/dev/null || chmod 600 "$ETC/stick.env.moving"
      chown --reference="$ETC/solus.env" "$ETC/stick.env.moving" 2>/dev/null || true
      mv "$ETC/stick.env.moving" "$ETC/stick.env"
      rm -f "$ETC/solus.env"
    fi
    for _cfg in "$ETC"/config*.yaml; do
      [ -f "$_cfg" ] || continue
      sed -i -e 's/SOLUS_/STICK_/g' \
        -e 's#/etc/solus#/etc/stick#g; s#/opt/solus#/opt/stick#g; s#/var/lib/solus#/var/lib/stick#g' "$_cfg"
    done
    for _suf in "" -wal -shm; do
      if [ -e "$DATADIR/solus.db$_suf" ] && [ ! -e "$DATADIR/stick.db$_suf" ]; then
        mv "$DATADIR/solus.db$_suf" "$DATADIR/stick.db$_suf"
      fi
    done
    rm -f "$DATADIR/solus.pid" "$DATADIR/solus.lock"
    if [ -z "$ROOT" ]; then
      if id -u solus >/dev/null 2>&1 && ! id -u stick >/dev/null 2>&1; then
        usermod -l stick -d "$DATA" solus && groupmod -n stick solus 2>/dev/null || true
      fi
      if id -u solus-shell >/dev/null 2>&1 && ! id -u stick-shell >/dev/null 2>&1; then
        usermod -l stick-shell solus-shell && groupmod -n stick-shell solus-shell 2>/dev/null || true
      fi
    fi
    rm -f "$UNIT_DIR/solus.service" "$BIN_DIR/solus-ctl" "$BIN_DIR/solus-health.sh" \
      "$LOGROTATE_DIR/solus" "${ROOT}/etc/sudoers.d/solus-update"
    if [ "${STICK_NO_SYSTEMD:-0}" != "1" ] && [ -z "$ROOT" ]; then
      systemctl daemon-reload 2>/dev/null || true
    fi
    printf '  moved: %s, %s, %s; settings, database and users now use the Stick names\n' "$PREFIX" "$ETC" "$DATA"
  fi
fi

mark_incomplete
# WHAT WAS THERE BEFORE (main 12-16): a re-run over a box that is already right
# must not restart a healthy service. These two checksums are how the last step
# knows whether anything it wrote actually differs.
UNIT_BEFORE=$(md5sum "$UNIT_DIR/stick.service" 2>/dev/null | cut -d" " -f1) || true
ENV_BEFORE=$(md5sum "$ETC/stick.env" 2>/dev/null | cut -d" " -f1) || true
say "Stick install: $REPO ($BRANCH) -> $PREFIX"
printf '  branch %s, user %s, config %s, data %s\n' "$BRANCH" "$USER_NAME" "$ETC" "$DATA"
if [ -n "$REF_SHA" ]; then
  printf '  pinned to the commit %s: what lands will be checked against it\n' "$REF_SHA"
fi

# ------------------------------------------------------------ 1. host packages
step 1/9 "host packages"
if [ -n "$ROOT" ]; then
  printf '  test root: no packages to install\n'
elif command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  run apt-get update -qq
  run apt-get install -y -qq python3 python3-venv python3-pip git bubblewrap util-linux ca-certificates ffmpeg apparmor sudo
elif command -v dnf >/dev/null 2>&1; then
  run dnf install -y -q python3 python3-pip git bubblewrap util-linux ca-certificates ffmpeg sudo
elif command -v apk >/dev/null 2>&1; then
  run apk add --no-cache python3 py3-pip git bubblewrap util-linux ca-certificates ffmpeg sudo
else
  die "no apt-get, dnf or apk: install python3, python3-venv, git and bubblewrap, then re-run"
fi

# ------------------------------------------------- 1b. userns, for bwrap only
# Ubuntu 24.04 restricts unprivileged user namespaces for every process, so
# bubblewrap fails as any non-root user with "Creating new namespace failed:
# Permission denied" and the shell cannot be sandboxed at all. The profile in
# deploy/bwrap.apparmor grants userns, mount, umount and pivot_root to that one
# binary, with the host-wide restriction left on: turning the restriction off
# globally would remove a hardening for every process on his box to fix one.
if [ -z "$ROOT" ] && [ -f /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] \
   && [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)" = "1" ]; then
  step 1/9 "apparmor profile for bubblewrap"
  if command -v apparmor_parser >/dev/null 2>&1; then
    run install -m 0644 "$SRC_DIR/deploy/bwrap.apparmor" "$ROOT/etc/apparmor.d/bwrap"
    record "$ROOT/etc/apparmor.d/bwrap"
    if run apparmor_parser -r "$ROOT/etc/apparmor.d/bwrap"; then
      printf '  userns, mount, umount and pivot_root for /usr/bin/bwrap only\n'
      printf '  the host-wide userns restriction stays on\n'
    else
      printf '  the profile did not load: the sandbox will not start as %s\n' \
        "$USER_NAME"
      printf '  (bwrap cannot create a user namespace without it)\n'
    fi
  else
    printf '  no apparmor_parser on this box: the sandbox cannot start as a\n'
    printf '  non-root user while the userns restriction is on\n'
  fi
fi

# ------------------------------------------------------------- 2. swap, if small
step 2/9 "swap for a small host"
mem_mb=$(awk '/MemTotal/{printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 0)
# under a test root the swapfile and fstab are that root's, never the host's
swapfile="${ROOT}/swapfile"
fstab="${ROOT}/etc/fstab"
# ACTIVE SWAP IS WHAT THE KERNEL SAYS, NOT WHAT IS ON DISK (12-19). This step
# called a host swapped because a file existed at $swapfile. The box had a
# 1 GiB /swapfile dated 12-16 that was in no /proc/swaps at all, so it had no
# swap while a rehearsal installed into it, and the deploy was OOM-killed
# twice. A file on disk is a leftover, not swap: the active areas are read
# from /proc/swaps, and a test root stages its own table with STICK_SWAPS_FILE
# so a case never depends on the host it runs on.
swaps_file="${STICK_SWAPS_FILE:-/proc/swaps}"
swap_mb=0
if [ -r "$swaps_file" ]; then
  swap_mb=$(awk 'NR > 1 { s += $3 } END { printf "%d", s / 1024 }' \
    "$swaps_file" 2>/dev/null || echo 0)
fi
case "${swap_mb:-0}" in
  ''|*[!0-9]*) swap_mb=0 ;;
esac
if [ "$swap_mb" -gt 0 ]; then
  printf '  %s MB RAM, %s MB swap active: nothing to do\n' \
    "${mem_mb:-?}" "$swap_mb"
elif [ -e "$swapfile" ]; then
  # A SWAPFILE THAT IS NOT ENABLED IS A WARNING, NOT A PASS (12-19). The file
  # is there and the box still has no swap; saying "present" here is how the
  # box above went into a deploy with none.
  # AND A FILE THAT CANNOT BE ENABLED IS NOT "MERELY NOT ENABLED" (12-19).
  # Measured on the box: the warning said "enable it with: swapon /swapfile"
  # and swapon answered "skipping - it appears to have holes", because the file
  # is 1.0G apparent and 1.5K allocated. Advice that cannot be followed is
  # worse than none, so the file's own blocks are read before the advice is
  # chosen: a sparse file has to be recreated, not enabled.
  _apparent=$(stat -c %s "$swapfile" 2>/dev/null || echo 0)
  _blocks=$(stat -c %b "$swapfile" 2>/dev/null || echo 0)
  _allocated=$(( ${_blocks:-0} * 512 ))
  if [ "${_apparent:-0}" -gt 0 ] \
      && [ "${_allocated:-0}" -lt $(( ${_apparent:-0} / 10 * 9 )) ]; then
    printf '  WARNING: %s is on disk but unusable: %s MB apparent, %s MB allocated\n' \
      "$swapfile" "$(( ${_apparent:-0} / 1048576 ))" "$(( ${_allocated:-0} / 1048576 ))"
    printf '  a sparse file: swapon refuses it with "it appears to have holes"\n'
    printf '  recreate it, do not enable it:\n'
    printf '    rm -f %s && fallocate -l 1G %s && mkswap %s && swapon %s\n' \
      "$swapfile" "$swapfile" "$swapfile" "$swapfile"
    printf '  and add "%s none swap sw 0 0" to %s so it survives a reboot\n' \
      "$swapfile" "$fstab"
  else
    printf '  WARNING: %s is on disk but no swap is active, so this box has none\n' \
      "$swapfile"
    printf '  enable it with: swapon %s\n' "$swapfile"
    printf '  and add "%s none swap sw 0 0" to %s so it survives a reboot\n' \
      "$swapfile" "$fstab"
  fi
elif [ "${mem_mb:-0}" -lt 1500 ]; then
  step 2/9 "1 GB swapfile (${mem_mb} MB RAM, no swap yet)"
  # A swapfile is a nicety, not a requirement: on a ZFS root (or an overlay
  # that refuses holes) fallocate and swapon fail, and failing the whole
  # install over it would leave him with nothing running on a box that was
  # fine without swap. Say what happened and carry on.
  if [ "$DRY" = "1" ]; then
    printf '  would create a 1 GB swapfile\n'
  else
    # THE ERR TRAP IS OFF INSIDE THIS ONE (main 12-16). The trap fires on any
    # failing command, including one inside a command substitution, so a host
    # that refuses the swapfile killed the whole install at step 2 with exit
    # 255 and no sentence - the nicety became a hard requirement by accident.
    # Captured here and decided below, which is what the words already said.
    swap_rc=0
    # the `|| swap_rc=$?` is the load-bearing part: without it the failing
    # substitution trips the parent's ERR trap before the line after it runs,
    # and the install dies here with 255 whatever the branch below says
    swap_err=$( set +e; trap - ERR
      fallocate -l 1G "$swapfile" 2>&1 \
        && chmod 600 "$swapfile" \
        && mkswap "$swapfile" >/dev/null 2>&1 \
        && swapon "$swapfile" 2>&1 ) || swap_rc=$?
    if [ "$swap_rc" = 0 ]; then
      printf '  1 GB swapfile on\n'
      record "$swapfile"
      if [ -f "$fstab" ] && ! grep -q "^$swapfile " "$fstab"; then
        printf '%s none swap sw 0 0\n' "$swapfile" >> "$fstab"
        record "fstab:$swapfile"
      fi
    else
      rm -f "$swapfile"
      printf '  no swap: this host will not take a swapfile (%s)\n' \
        "$(printf '%s' "$swap_err" | tail -1)"
      printf '  continuing without it. On %s MB a pip install or a memory spike\n' \
        "${mem_mb:-?}"
      printf '  can take the agent down; give the host a swap zvol or a swap\n'
      printf '  partition if you want one.\n'
    fi
  fi
else
  printf '  %s MB RAM, no swap active: nothing to do at this size\n' \
    "${mem_mb:-?}"
fi

# --------------------------------------------------------------- 3. the user
step 3/9 "system user $USER_NAME"
if [ -n "$ROOT" ]; then
  printf '  test root: no system user\n'
  run install -d -m 0700 "$DATA" "$DATA/data"
  OWNER=""
elif id -u "$USER_NAME" >/dev/null 2>&1; then
  printf '  exists\n'
else
  nologin=$(command -v nologin || echo /bin/false)
  run useradd --system --create-home --home-dir "$DATA" --shell "$nologin" "$USER_NAME"
fi
[ -n "${OWNER+set}" ] || OWNER="-o $USER_NAME -g $USER_NAME"
# shellcheck disable=SC2086
run install -d $OWNER -m 0700 "$DATA"
# shellcheck disable=SC2086
run install -d $OWNER -m 0700 "$DATA/data"

# ------------------------------------------- 3b. a separate shell identity
# The service runs as $USER_NAME, and that user holds the keys: the env file,
# the config, the store and the vault pages are all readable by it. A shell
# command that runs as the same user can read every one of them. So it runs as
# its own user, which is in no group that reaches any of it.
step 3/9 "shell user ${SHELL_USER}"
SHELL_WORK="${ROOT}/var/lib/stick-work"
SHELL_OK=0
if [ -n "$ROOT" ]; then
  printf '  test root: no shell user\n'
elif id -u "$SHELL_USER" >/dev/null 2>&1; then
  printf '  %s exists\n' "$SHELL_USER"
  SHELL_OK=1
else
  nologin=$(command -v nologin || echo /bin/false)
  if getent group "$SHELL_USER" >/dev/null 2>&1 \
      || groupadd --system "$SHELL_USER" 2>/dev/null; then
    if useradd --system --no-create-home --home-dir "$SHELL_WORK" \
        --shell "$nologin" --gid "$SHELL_USER" "$SHELL_USER" 2>/dev/null; then
      printf '  created %s (a system user with no login and no home)\n' \
        "$SHELL_USER"
      # a user is not a path: the uninstall can only remove it if the manifest
      # names it. Only when this install made it, never when it found it.
      record "user:$SHELL_USER"
      record "group:$SHELL_USER"
      SHELL_OK=1
    else
      printf '  could not create %s: shell commands will run as %s\n' \
        "$SHELL_USER" "$USER_NAME"
    fi
  else
    printf '  could not create the group %s: shell commands will run as %s\n' \
      "$SHELL_USER" "$USER_NAME"
  fi
fi
if [ "$SHELL_OK" = "1" ] && [ -z "$ROOT" ] \
   && ! command -v setpriv >/dev/null 2>&1 \
   && ! command -v runuser >/dev/null 2>&1; then
  printf '  no setpriv and no runuser: a shell command cannot drop to %s, so it\n' \
    "$SHELL_USER"
  printf '  runs as %s, the user that holds the keys. Install util-linux.\n' \
    "$USER_NAME"
fi
if [ "$SHELL_OK" != "1" ] && [ -z "$ROOT" ]; then
  # THE FOLDER IS MADE WHETHER OR NOT THE SHELL USER CHECK PASSED (main
  # 12-16). It was created inside that branch, so on a box where the check
  # failed the env file named a path that did not exist: ensure_workspace()
  # then tried to makedirs it as the app user, could not create under
  # root-owned /var/lib, returned "", and every shell command was refused -
  # the same symptom as before, on a new path.
  install -d -m 2770 -o "$USER_NAME" -g "$USER_NAME" "$SHELL_WORK" \
    && record "$SHELL_WORK" \
    && printf '  %s made for the shell (the shell user is not in use yet)\n' \
      "$SHELL_WORK"
fi
if [ "$SHELL_OK" = "1" ] && [ -z "$ROOT" ]; then
  # the folder a command may write in: his user owns it, the shell user's
  # group writes it (setgid so new files keep the group), and neither group
  # is the one that reads the config
  install -d -m 2770 -o "$USER_NAME" -g "$SHELL_USER" "$SHELL_WORK"
  record "$SHELL_WORK"
  usermod -aG "$SHELL_USER" "$USER_NAME" 2>/dev/null \
    && printf '  %s may write %s too\n' "$USER_NAME" "$SHELL_WORK"
  # a folder he set himself gets the same treatment, never a move: shared with
  # the shell user's group and setgid, or said plainly if that cannot be done
  his_folder=""
  if [ -f "$ETC/stick.env" ]; then
    his_folder=$(sed -n 's/^STICK_WORKSPACE_ROOT=//p' "$ETC/stick.env" 2>/dev/null | tail -1)
  fi
  if [ -n "$his_folder" ] && [ "$his_folder" != "$SHELL_WORK" ]; then
    if [ -d "$his_folder" ]; then
      if chgrp "$SHELL_USER" "$his_folder" 2>/dev/null \
          && chmod g+ws "$his_folder" 2>/dev/null; then
        printf '  his folder %s is shared with %s (group, setgid): a command\n' \
          "$his_folder" "$SHELL_USER"
        printf '  can write there and he is not moved off it\n'
      else
        printf '  could not share %s with %s: it is not owned by %s, or it is\n' \
          "$his_folder" "$SHELL_USER" "$USER_NAME"
        printf '  on another filesystem. His setting is left alone, and a shell\n'
        printf '  command will not be able to write there.\n'
      fi
    else
      printf '  his folder %s does not exist yet; nothing to share\n' "$his_folder"
    fi
  fi
fi

# --------------------------------------------------------------- 4. the code
step 4/9 "code in $PREFIX"
if [ "$DRY" != "1" ]; then
  # an upgrade run from the box needs a credential too: without one the fetch
  # waits for a password nobody is there to type
  if [ -z "${STICK_GIT_TOKEN:-}" ] && [ -f "$ETC/git-token" ]; then
    STICK_GIT_TOKEN=$(cat "$ETC/git-token")
  fi
  ASKPASS=""
  if [ -n "${STICK_GIT_TOKEN:-}" ]; then
    # the token goes in a 0600 helper, never in argv: `ps` is world-readable
    ASKPASS=$(mktemp)
    chmod 700 "$ASKPASS"
    printf '#!/bin/sh\ncase "$1" in *sername*) echo x-access-token ;; *) echo "%s" ;; esac\n' \
      "$STICK_GIT_TOKEN" > "$ASKPASS"
    export GIT_ASKPASS="$ASKPASS" GIT_TERMINAL_PROMPT=0
  fi
  cleanup() { if [ -n "${ASKPASS:-}" ]; then rm -f "$ASKPASS"; fi; return 0; }
  trap cleanup EXIT

  # A HEX NAME THAT IS A BRANCH IS A BRANCH (main 12-16). The ref above is
  # treated as a commit when it looks like one, and a branch called decade12
  # would be read as a commit and then fail at the fetch with a message about
  # a missing commit. So the remote is asked once: if a head of that name
  # exists, this is a branch and the commit path is not taken.
  REMOTE_SAID=""
  # THE ORDINARY CASE IS A BRANCH NAME, AND IT IS RESOLVED HERE TOO (12-19).
  # This block used to run only when REF_SHA was already set, so a deploy by
  # branch name - which is how the box deployed all night - never resolved
  # anything: it fetched origin/$BRANCH later and took whatever was there by
  # then, and the final verification, guarded by the same condition, never ran.
  # Asking here covers both, at the point the remote is already being asked, so
  # a dry run and an offline run are unaffected. The consequence is that a
  # branch deploy lands DETACHED at that commit, which is the only state that
  # cannot decay: "on main" is a claim that is false the moment main moves, and
  # it is the claim that produced two tree mismatches on the box.
  if true; then
    _ls_err=$(mktemp)
    if ! _ls_out=$(git ls-remote --heads "$REPO" "$BRANCH" 2>"$_ls_err"); then
      # THE REMOTE AND THE COMMIT ARE DIFFERENT PROBLEMS (main 12-16): a
      # network failure here must not be reported later as "that commit is
      # not on the remote", because the operator does something different
      # about each one. The words are kept and used by whichever failure
      # follows.
      # the first line that says what went wrong, not the last line of a
      # three-line hint ("and the repository exists" tells nobody anything)
      REMOTE_SAID=$(grep -m1 -E 'fatal|error|denied' "$_ls_err" 2>/dev/null \
        || head -1 "$_ls_err" 2>/dev/null)
      printf '  the remote could not be asked about %s (%s)\n' \
        "$BRANCH" "${REMOTE_SAID:-no answer}"
    elif [ -n "$_ls_out" ]; then
      # A BRANCH IS RESOLVED TO A COMMIT ONCE, HERE (12-19). Deploying the
      # branch meant the install fetched origin/$BRANCH again later and took
      # whatever was there by then, so a deploy that ran while main moved
      # installed a tree nobody asked for and still exited 0 with the
      # difference as a printed line. The answer this command already holds
      # is the pin: resolve it once, and the pinned path below fetches,
      # verifies that exact commit and dies if it is not the tree that lands.
      _resolved=$(printf '%s\n' "$_ls_out" | awk 'NR==1{print $1}')
      if [ -n "$_resolved" ]; then
        REF_SHA="$_resolved"
        printf '  %s is a branch on the remote: resolved to the commit %s now,\n' \
          "$BRANCH" "$(printf '%s' "$REF_SHA" | cut -c1-12)"
        printf '  so what lands is this commit and not whatever the branch is by then\n'
      else
        printf '  %s is a branch on the remote, not a commit: deploying the branch\n' \
          "$BRANCH"
        REF_SHA=""
      fi
    fi
    rm -f "$_ls_err"
  fi

  # WHAT IS RUNNING IS NOT WHAT IS ON DISK (main 12-18). The deploy wrapper
  # checked out 804f7907, the install compared that code with itself, concluded
  # nothing had changed and left the old process on e2e8a82d running while
  # printing success; only infra reading the running sha from health caught it.
  # So the build is asked of the process, here, before anything below can move
  # the code out from under it.
  RUNNING_ASK=0
  RUNNING_BUILD=$(running_build_asked) || RUNNING_ASK=$?
  if [ "$RUNNING_ASK" != "0" ]; then
    # the API could not be asked. The process's own boot record can still say
    # which build it loaded, as long as /proc shows that same process alive.
    if _recorded_build=$(running_build_recorded); then
      RUNNING_BUILD="$_recorded_build"
      RUNNING_ASK=5
    fi
  fi

  if [ -d "$PREFIX/.git" ]; then
    # BEFORE ANY GIT COMMAND THAT WRITES THE INDEX (main 12-17): a checkout killed
    # mid-write leaves .git/index.lock behind, and every later git command in that
    # repo dies with "Unable to create '.git/index.lock': File exists. Another git
    # process seems to be running in this repository". Measured on wayset-gpu: the
    # re-run over a torn tree exited 128 with exactly that line and restored
    # nothing, because the removal was only on the "already current" path and this
    # run had a different commit to move to. The manifest says the last run did
    # not finish and this run holds the install lock, so the lock is that run's
    # leftover.
    if [ "$PREVIOUS_INCOMPLETE" = "1" ] && [ -e "$PREFIX/.git/index.lock" ]; then
      printf '  a run that was killed left .git/index.lock behind: removing it\n'
      rm -f "$PREFIX/.git/index.lock" \
        || die "$PREFIX/.git/index.lock is there and could not be removed, so the code cannot be restored. Nothing was started."
    fi
    if [ -n "$REF_SHA" ]; then
      # every ref, because a commit is not advertised by name
      git -C "$PREFIX" fetch --quiet origin
      old_rev=$(git -C "$PREFIX" rev-parse HEAD)
      new_rev=$(git -C "$PREFIX" rev-parse --verify --quiet "$REF_SHA^{commit}")
      if [ -z "$new_rev" ]; then
        if [ -n "$REMOTE_SAID" ]; then
          die "the remote could not be reached to look for the commit $REF_SHA (${REMOTE_SAID}). Nothing was changed."
        fi
        die "the commit $REF_SHA is not on this box's remote. Nothing was changed."
      fi
    else
      git -C "$PREFIX" fetch --quiet origin "$BRANCH"
      old_rev=$(git -C "$PREFIX" rev-parse HEAD)
      new_rev=$(git -C "$PREFIX" rev-parse "origin/$BRANCH")
    fi
    if [ "$old_rev" = "$new_rev" ]; then
      # HEAD MATCHING IS NOT THE TREE MATCHING (main 12-17). A checkout killed
      # after it moved HEAD and before it wrote the files leaves the right
      # commit on the box with the wrong files in it. Measured on wayset-gpu:
      # HEAD at the new commit, VERSION back at the old one, and the re-run said
      # "already current, the code needs nothing" and started the box on that.
      # AN INTERRUPTED RUN'S TREE IS OURS, WHETHER OR NOT GIT CALLS IT DIRTY
      # (main 12-17). A checkout killed mid-write leaves the commit on the box
      # with a file that is not what that commit says, and `git status` calls
      # the tree CLEAN: measured on wayset-gpu, a 2GB file 50MB short, status
      # empty, because the killed run had already written the index entry for
      # it. So the heal asks status nothing - it restores the commit and says
      # so. Dirt detection is kept for the case where the last run finished,
      # where a difference really is somebody's own edit.
      if [ "$PREVIOUS_INCOMPLETE" = "1" ]; then
        printf '  the last install stopped before its last step, so the files in\n'
        printf '  %s are not trusted. Restoring them from %s:\n' "$PREFIX" "${new_rev:0:12}"
        git -C "$PREFIX" checkout --quiet -f --detach "$new_rev" \
          || die "the tree in $PREFIX could not be restored to ${new_rev:0:12}. Nothing was started."
        # AND `checkout -f` IS NOT ENOUGH (main 12-17): it still trusts the index
        # it was killed with, and skips any file whose recorded stat matches what
        # is on disk - which is precisely the file a killed checkout truncated.
        # checkout-index writes every file from the index and asks nothing, so
        # what ends up on disk is the commit and not a mixture of the two.
        # A SKIP-WORKTREE BIT HIDES A FILE FROM BOTH (main 12-19): status
        # does not look at it and checkout-index does not write it, so a file
        # flagged that way stayed torn after "restored:". The flags are this
        # run's to clear: the tree is the commit, not a mixture.
        # LOWERCASE `s` IS STILL SKIP-WORKTREE (main 12-19): ls-files -v tags
        # a file that is assume-unchanged as well with `s`, and a filter on `S`
        # alone left that one torn. checkout-index -f writes assume-unchanged
        # files, so only the skip-worktree bit has to go.
        git -C "$PREFIX" ls-files -v | sed -n 's/^[Ss] //p' \
          | git -C "$PREFIX" update-index --no-skip-worktree --stdin \
          || die "the files in $PREFIX could not be cleared for a restore to ${new_rev:0:12}. Nothing was started."
        git -C "$PREFIX" checkout-index -a -f \
          || die "the files in $PREFIX could not be written from ${new_rev:0:12}. Nothing was started."
        printf '  restored: %s\n' "$(git -C "$PREFIX" rev-parse HEAD)"
      else
        dirty=$(git -C "$PREFIX" status --porcelain --untracked-files=no 2>/dev/null || true)
        if [ -n "$dirty" ]; then
          printf '  the commit in %s is the one that was asked for, but the files in it\n' "$PREFIX"
          printf '  are not that commit. These are the files that differ:\n'
          printf '%s\n' "$dirty" | head -20 | sed 's/^/    /'
          printf '  Nothing was started, and nothing was overwritten: these may be edits of\n'
          printf '  your own. To take the commit as it is:\n'
          printf '    git -C %s checkout -f --detach %s\n' "$PREFIX" "${new_rev:0:12}"
          printf '  and run this command again.\n'
          die "the working tree does not match ${new_rev:0:12}. Nothing was changed."
        fi
      fi
      # the code needs nothing, but "nothing to do" is only true if the box is
      # actually running it. A stopped service stayed stopped here, and the
      # installer said everything was fine: re-running it is what an operator
      # does when the agent is not answering, so it has to leave it answering.
      was=$("$(stick_py)" -c 'import sys;sys.path.insert(0,sys.argv[1]);exec("try:\n from stick import releases\nexcept ImportError:\n from solus import releases");i=releases.info();print(i["version"]+" ("+i["build"]+")")' "$PREFIX/backend" 2>/dev/null || true)
      if [ -n "$was" ]; then
        printf '  already current: %s, the code needs nothing\n' "$was"
      else
        # AN UNREADABLE VERSION IS NOT "?" (main 12-17): the line read
        # "already current: ?, the code needs nothing", which reads as a
        # judgement when it is a failure to read one file. Name the file and
        # claim nothing. A box whose venv is not built yet reaches here
        # legitimately, so this says what is not known and carries on.
        printf '  already current: the checkout is at %s, the code needs nothing\n' "${old_rev:0:12}"
        printf '  but what version that is could not be read: %s/VERSION, or the venv\n' "$PREFIX"
        printf '  that reads it, is not there yet. No version is claimed for this box.\n'
      fi
      if [ "${STICK_NO_SYSTEMD:-0}" = "1" ]; then
        printf '  rehearsal: systemd is not called here\n'
      elif systemctl is-active --quiet stick 2>/dev/null; then
        if ! must_restart_for_build; then
          printf '  and the service is running this code\n'
        else
          # running, and not on this code: say which, rather than let the
          # restart below arrive as a surprise under "the service is running"
          printf '  and the service is running, but not on this code:\n'
          say_not_this_code
          printf '  so it is restarted below: the files being right is not the\n'
          printf '  process being right\n'
        fi
      else
        printf '  but the service is NOT running: starting it\n'
        set -a; . "$ETC/stick.env"; set +a
        if ! ( cd "$PREFIX/backend" && runuser -u "$USER_NAME" -- \
            "$PREFIX/venv/bin/python" -m stick --check "$ETC/config.yaml" ); then
          die "the service is not running and the preflight refused to start it (above)"
        fi
        systemctl restart stick || die "the service did not start; see: journalctl -u stick -n 40"
        printf '  started; it was already on %s\n' "$was"
      fi
      # THE CODE IS ONLY PART OF THE BOX (main 12-16). This used to exit here
      # with "nothing changed", so an install over a box that already had the
      # right code never installed the unit, the env file, the sudoers rule or
      # the AppArmor profile - and then marked itself complete. The manifest
      # ended up describing the run instead of the box, and an uninstall from
      # it left the code, the unit and stick-ctl behind. The code needs
      # nothing, so skip the update-only work below and carry on.
      CODE_CURRENT=1
    fi
    if [ "${CODE_CURRENT:-0}" != "1" ]; then
    if [ -n "$REF_SHA" ]; then
      printf '  updating the existing checkout to the commit %s\n' "$REF_SHA"
    else
      printf '  updating the existing checkout to origin/%s\n' "$BRANCH"
    fi

    # BEFORE anything changes: would the new build's migrations run on his
    # data? They are run on a copy, so a failure costs nothing and the old
    # version keeps running
    if [ -f "$DATADIR/stick.db" ] && [ -f "$ETC/config.yaml" ]; then
      step 4b/9 "upgrade preflight"
      wt=$(mktemp -d)
      if git -C "$PREFIX" worktree add --detach --quiet "$wt" \
          "${REF_SHA:-origin/$BRANCH}" 2>/dev/null; then
        # run it from the worktree: `-m stick` imports from the working
        # directory first, and the working directory here is not that tree
        if ! ( cd "$wt/backend" && PYTHONPATH="$wt/backend" "$(stick_py)" \
            -m stick --upgrade-check "$ETC/config.yaml" ); then
          git -C "$PREFIX" worktree remove --force "$wt" 2>/dev/null \
            || rm -rf "$wt"
          was=$("$(stick_py)" -c 'import sys;sys.path.insert(0,sys.argv[1]);exec("try:\n from stick import releases\nexcept ImportError:\n from solus import releases");i=releases.info();print(i["version"]+" ("+i["build"]+")")' "$PREFIX/backend" 2>/dev/null || echo "?")
          die "the upgrade cannot run: a migration failed above. Nothing was changed; still running $was"
        fi
        git -C "$PREFIX" worktree remove --force "$wt" 2>/dev/null \
          || rm -rf "$wt"
      else
        printf '  could not stage the new revision, so the preflight was skipped\n'
      fi
    fi

    # remember what we are replacing: the version, the build, the revision and
    # the schema, so --rollback knows whether the data moved under it
    schema_now=$("$(stick_py)" -c 'import sqlite3,sys;c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True);print(c.execute("PRAGMA user_version").fetchone()[0])' "$DATADIR/stick.db" 2>/dev/null || echo 0)
    "$(stick_py)" - "$DATADIR" "$PREFIX" "$old_rev" "$schema_now" <<'PYEOF'
import json, os, sys
sys.path.insert(0, os.path.join(sys.argv[2], "backend"))
try:
    from stick import releases
except ImportError:      # the code on disk predates the rename (12-22)
    from solus import releases
data, prefix, rev, schema = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
os.makedirs(data, exist_ok=True)
i = releases.info()
with open(os.path.join(data, ".previous-version"), "w") as f:
    json.dump({"version": i["version"], "build": i["build"],
               "revision": rev, "schema": int(schema or 0), "backup": ""}, f,
              indent=2)
print("  recorded the version being replaced:", i["version"], "(" + i["build"] + ")")
PYEOF
    if [ -n "$REF_SHA" ]; then
      git -C "$PREFIX" checkout --quiet -f --detach "$REF_SHA"
    else
      git -C "$PREFIX" checkout --quiet -f -B "$BRANCH" "origin/$BRANCH"
    fi
    if [ -n "$REF_SHA" ]; then
      git -C "$PREFIX" reset --hard --quiet "$REF_SHA"
    else
      git -C "$PREFIX" reset --hard --quiet "origin/$BRANCH"
    fi

    # the code is new now, so bring his data up to it here rather than
    # leaving it to the first start: an upgrade either finishes migrated or
    # says why not.
    #
    # ASK FIRST, READ-ONLY, WHETHER THERE IS ANYTHING TO DO (main 12-17).
    # --migrate against a live store unlinks the running instance's -wal and
    # -shm: measured on wayset-gpu three times, it printed "already at schema 4,
    # nothing to do" and the files were gone while the instance kept the deleted
    # inodes. So it must never run while the service holds the store. It must
    # also not stop the service just to discover there was nothing to do, which
    # would turn every upgrade into downtime: the schema on disk is read from the
    # store itself, read-only, and compared with what this code wants.
    if [ -f "$DATADIR/stick.db" ] && [ -f "$ETC/config.yaml" ]; then
      schema_on_disk=$("$(stick_py)" -c 'import sqlite3,sys;c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True);print(c.execute("PRAGMA user_version").fetchone()[0])' "$DATADIR/stick.db" 2>/dev/null || echo "")
      schema_in_code=$("$(stick_py)" -c 'import sys;sys.path.insert(0,sys.argv[1]);exec("try:\n from stick import migrations\nexcept ImportError:\n from solus import migrations");print(migrations.CURRENT)' "$PREFIX/backend" 2>/dev/null || echo "")
      if [ -n "$schema_on_disk" ] && [ -n "$schema_in_code" ] \
          && [ "$schema_on_disk" = "$schema_in_code" ]; then
        printf '  the data is at schema %s and this code wants %s: nothing to migrate\n' \
          "$schema_on_disk" "$schema_in_code"
      else
        step 4c/9 "migrate his data"
        printf '  the data is at schema %s and this code wants %s: migrating\n' \
          "${schema_on_disk:-unknown}" "${schema_in_code:-unknown}"
        SERVICE_STOPPED=0
        if [ "${STICK_NO_SYSTEMD:-0}" != "1" ] && systemctl is-active --quiet stick 2>/dev/null; then
          printf '  stopping the service: a migration cannot run against a live store\n'
          systemctl stop stick || die "the service could not be stopped, so the migration was not attempted. Nothing was changed; it is still running the old code."
          SERVICE_STOPPED=1
        fi
        if ! ( cd "$PREFIX/backend" && PYTHONPATH="$PREFIX/backend" \
            "$(stick_py)" -m stick --migrate "$ETC/config.yaml" ); then
          if [ "$SERVICE_STOPPED" = "1" ]; then
            die "the migration failed (above). The code is the new revision, the data is not migrated, and the service is STOPPED: run this command again to retry, or 'systemctl start stick' to go back to the old code with the data as it was"
          fi
          die "the migration failed (above). The code is the new revision but the data is not migrated; run --rollback to go back"
        fi
      fi
    fi
    fi
  else
    printf '  cloning %s (%s)\n' "$REPO" "$BRANCH"
    rm -rf "$PREFIX"
    if [ -n "$REF_SHA" ]; then
      git clone --quiet "$REPO" "$PREFIX"
      git -C "$PREFIX" fetch --quiet origin
      git -C "$PREFIX" checkout --quiet --detach "$REF_SHA" \
        || die "the commit $REF_SHA is not in $REPO. Nothing was installed."
    else
      git clone --quiet --branch "$BRANCH" "$REPO" "$PREFIX"
    fi
  fi
  record "$PREFIX"
  cleanup
  trap - EXIT
else
  printf '  would fetch %s (%s) into %s\n' "$REPO" "$BRANCH" "$PREFIX"
fi

# --------------------------------------------------------------- 5. the venv
# WHAT LANDED, SAID OUT LOUD AND CHECKED (main 12-16). A deploy that
# silently installs something other than what was asked for is worse than a
# failed one, so the commit on disk is compared with the commit requested
# before a single thing is started.
_head_now=$(git -C "$PREFIX" rev-parse HEAD 2>/dev/null || echo "")
if [ -n "$REF_SHA" ]; then
  _want_now=$(git -C "$PREFIX" rev-parse --verify --quiet "$REF_SHA^{commit}" 2>/dev/null || echo "")
  if [ -z "$_want_now" ]; then
    if [ -n "${REMOTE_SAID:-}" ]; then
      die "the remote could not be reached to check the commit $REF_SHA (${REMOTE_SAID}), so what is on this box is not known. Nothing was started."
    fi
    die "the commit that was asked for ($REF_SHA) cannot be verified in $PREFIX, so what is on this box is not known. Nothing was started."
  fi
  if [ "$_head_now" != "$_want_now" ]; then
    die "the code in $PREFIX is ${_head_now:0:12}, not the commit that was asked for ($REF_SHA). Nothing was started."
  fi
fi
printf '  code: %s\n' "${_head_now:0:12}"

# STAMP THE BUILD THE PROCESS WILL REPORT (main 12-18). buildinfo asks the
# environment, then stick/BUILD, then git in the package directory - and on
# this box the git fallback cannot work: the process runs as $USER_NAME, the
# checkout is owned by root, and git refuses with "detected dubious ownership",
# so /status reported version 1.0.0 with build "unknown" while the code on disk
# was a real sha. The installer is the one thing here that knows which commit
# it just put on the box, so it writes that where the package reads it first
# (BUILD is git-ignored, and an untracked file is not what the dirty check
# looks at). The no-op rule compares the process's answer with the commit on
# disk; the stamp is written from that same commit, so the two agree by
# construction, and "unknown" now means only "this code predates the stamp".
# The package directory is backend/stick since the rename (12-22) and
# backend/solus before it; the stamp goes where that checkout's code reads it.
_pkgdir="$PREFIX/backend/solus"
[ -d "$PREFIX/backend/stick" ] && _pkgdir="$PREFIX/backend/stick"
if [ -d "$_pkgdir" ] && [ -n "$_head_now" ]; then
  if [ "$DRY" = "1" ]; then
    printf '  would stamp the build: %s\n' "${_head_now:0:12}"
  else
    printf '%s\n' "${_head_now:0:12}" > "$_pkgdir/BUILD" \
      || die "the build stamp could not be written to $_pkgdir/BUILD, so the box could not say which build it is running. Nothing was started."
    printf '  build stamp: %s\n' "${_head_now:0:12}"
  fi
fi

step 5/9 "python venv + dependencies"
if [ "${STICK_TEST_FAST:-0}" = "1" ] && [ "$DRY" != "1" ]; then
  printf '  test run: venv and pip skipped\n'
  mkdir -p "$PREFIX/venv/bin"
  ln -sf "$(command -v python3)" "$PREFIX/venv/bin/python"
else
  if [ ! -x "$PREFIX/venv/bin/python" ]; then
    run python3 -m venv "$PREFIX/venv"
  fi
  # A slow index is not a missing package. On the proof box pip answered
  # "from versions: none" for cryptography and a minute later the same index
  # served 51.0.1: one attempt with a short timeout reads like the package
  # does not exist, and stops an install that would have worked.
  pip_install() {
    attempt=1
    while [ "$attempt" -le 3 ]; do
      # PIP'S OWN WORDS DECIDE WHICH FAILURE THIS IS (main 12-16): the old
      # code called every failure the network, so an index that answered and
      # said it had no matching version was reported as a broken link, and the
      # operator was sent to check DNS for a bad pin. Its output is kept and
      # shown, so nothing is hidden from the person watching.
      if _said=$(run "$PREFIX/venv/bin/pip" install --quiet --retries 10 \
          --timeout 120 -r "$1" 2>&1); then
        [ -n "$_said" ] && printf '%s\n' "$_said"
        return 0
      fi
      printf '%s\n' "$_said"
      case "$_said" in
        *"Could not find a version"*|*"No matching distribution"*|*"from versions:"*)
          printf '  pip reached the package index and it has nothing matching a\n'
          printf '  requirement in %s. That is the requirement or the pin, not\n' "$1"
          printf '  the link: the index answered. Fix it, then run this command\n'
          printf '  again: it continues from this step.\n'
          return 1 ;;
      esac
      if [ "$attempt" -lt 3 ]; then
        printf '  the package index did not answer (attempt %s of 3); waiting %ss\n' \
          "$attempt" "$((attempt * 5))"
        sleep "$((attempt * 5))"
      fi
      attempt=$((attempt + 1))
    done
    printf '  pip could not reach the package index after 3 attempts. That is the\n'
    printf '  network, not a missing package: the same versions install on a working\n'
    printf '  link. Check the proxy or DNS, then run this command again: it continues\n'
    printf '  from this step and does not redo the ones above.\n'
    return 1
  }
  run "$PREFIX/venv/bin/pip" install --quiet --retries 10 --timeout 120 \
    --upgrade pip \
    || printf "  could not upgrade pip; the venv's own pip is used\n"
  # A VENV WITHOUT ITS PACKAGES IS NOT A VENV (main 12-16): this returned 1
  # after three attempts and nothing looked at it, so the install carried on
  # with a python that could not import the app and failed three steps later
  # under a different name.
  # THE TRAP MUST FIRE HERE (main 12-16): this branch used to print its own
  # lines and `exit 1`, and exit does not run an ERR trap, so "install: it did
  # NOT finish", the step and the re-run line were never printed on the one
  # failure an operator is most likely to hit. The specific wording stays, and
  # unfinished() says the rest.
  _pip_rc=0
  pip_install "$PREFIX/backend/requirements.txt" || _pip_rc=$?
  if [ "$_pip_rc" -ne 0 ]; then
    printf '\ninstall: the python dependencies are not installed, so the app\n'
    printf 'cannot run. Fix what is printed above and run this same command\n'
    printf 'again: it continues from here.\n'
    unfinished "$_pip_rc" \
      "pip install -r $PREFIX/backend/requirements.txt"
    exit "$_pip_rc"
  fi
  # A SHORT ENVIRONMENT IS NOT A BROKEN BUILD (main 12-16): a venv thirty
  # packages short does not fail loudly, it makes every import that needs one
  # of them fail as a test, and a box with a short environment was read as a
  # box with broken code. env_guard asks the venv it just built whether it has
  # what requirements.txt declares, in his terms, before anything reports a
  # result from here.
  _dep_rc=0
  env_guard "$PREFIX" "$PREFIX/backend/requirements.txt" || _dep_rc=$?
  if [ "$_dep_rc" -ne 0 ]; then
    unfinished "$_dep_rc" \
      "python -m stick.envcheck $PREFIX/backend/requirements.txt"
    exit "$_dep_rc"
  fi
fi

# ------------------------------------------------------------- 6. config file
step 6/9 "config $ETC/config.yaml"
run install -d -m 0755 "$ETC"
if [ -f "$ETC/config.yaml" ]; then
  printf '  exists: left as it is (edit it and restart stick)\n'
elif [ "$DRY" = "1" ]; then
  printf '  would write it from config.example.yaml with the deploy overrides\n'
else
  cp "$PREFIX/backend/config.example.yaml" "$ETC/config.yaml"
  # targeted line edits keep the example's comments readable
  sed -i \
    -e 's|^deployment: .*|deployment: "the owner'"'"'s VPS (systemd)"|' \
    -e '/^telegram:/,/^[a-z]/{s|^  enabled: .*|  enabled: true|}' \
    -e '/^telegram:/,/^[a-z]/{s|^  allowed_users: .*|  allowed_users: []|}' \
    -e '/^paths:/,/^[a-z]/{s|^  data: .*|  data: '"$DATA"'/data|}' \
    -e '/^limits:/,/^[a-z]/{s|^  workers: .*|  workers: 2|}' \
    -e '/^services:/,/^[a-z]/{s|^  app_api: .*|  app_api: false|}' \
    "$ETC/config.yaml"
  # the allowlist is the one line that must not be guessed: set it here
  if [ -n "${STICK_TG_USER_ID:-}" ]; then
    sed -i -E "s|^  allowed_users: .*|  allowed_users: [${STICK_TG_USER_ID}]|" \
      "$ETC/config.yaml"
  fi
  # the edits above are the deploy: prove they landed before starting anything
  "$PREFIX/venv/bin/python" - "$ETC/config.yaml" "$DATA" <<'PY' || die "config rewrite failed"
import sys, yaml
path, data = sys.argv[1], sys.argv[2]
doc = yaml.safe_load(open(path))
tg = doc.get("telegram") or {}
want = {"telegram.enabled": tg.get("enabled") is True,
        "paths.data": (doc.get("paths") or {}).get("data") == data + "/data",
        "services.app_api": (doc.get("services") or {}).get("app_api") is False}
bad = [k for k, ok in want.items() if not ok]
if bad:
    print("not applied: " + ", ".join(bad))
    sys.exit(1)
print("  overrides applied: telegram on, data %s/data, app api off" % data)
PY
  [ -n "$ROOT" ] || chown root:"$USER_NAME" "$ETC/config.yaml"
  chmod 0640 "$ETC/config.yaml"
fi

# ----------------------------------------------------------- 7. the env file
step 7/9 "keys in $ETC/stick.env"
envfile="$ETC/stick.env"
if [ "$DRY" = "1" ]; then
  printf '  would write %s (0600, owner %s) with the keys from the environment\n' "$envfile" "$USER_NAME"
else
  touch "$envfile"; chmod 600 "$envfile"
  [ -n "$ROOT" ] || chown "$USER_NAME" "$envfile"
  set_kv() {   # set_kv NAME VALUE - replace the line or append it; no echo
    local name="$1" value="$2"
    [ -z "$value" ] && return 0
    if grep -q "^$name=" "$envfile"; then
      python3 - "$envfile" "$name" "$value" <<'PY'
import sys
path, name, value = sys.argv[1:4]
lines = open(path).read().splitlines()
lines = [f"{name}={value}" if l.startswith(name + "=") else l for l in lines]
open(path, "w").write("\n".join(lines) + "\n")
PY
    else
      printf '%s=%s\n' "$name" "$value" >> "$envfile"
    fi
  }
  # where the key files are, so the deny rules can refuse a command that
  # names them without guessing at a path
  set_kv STICK_ENV_FILE "$envfile"
  set_kv STICK_TG_TOKEN "${STICK_TG_TOKEN:-}"
  set_kv STICK_TG_ENABLED 1
  set_kv STICK_TG_ALLOWED_USERS "${STICK_TG_USER_ID:-}"
  # A KEY ALREADY IN THE FILE IS HIS (main 12-16). set_kv writes nothing when
  # it was given nothing, so an upgrade run without the keys in its
  # environment leaves the file's keys alone rather than blanking them - a
  # data-loss bug that would hit every existing install and stay invisible
  # until his bot stopped answering. The line below says which keys were kept,
  # by NAME only, so an operator can see the file was not emptied without any
  # value being printed.
  env_given=""
  for k in OPENROUTER_API_KEY NVIDIA_API_KEY NVIDIA_API_KEY_2 GROQ_API_KEY \
           ZAI_API_KEY AMD_API_KEY KILO_API_KEY; do
    if [ -n "${!k:-}" ]; then
      set_kv "$k" "${!k:-}"
      env_given="$env_given $k"
    fi
  done
  # AN EMPTY KEEP-LIST IS A NO-OP, NOT AN ERROR (main 12-16). grep exits 1 when
  # nothing matches, and with pipefail and set -e that turned a keyless install
  # - the one the README documents - into a silent abort at step 7 of 9.
  kept=$( { sed -n 's/^\([A-Z][A-Z0-9_]*\)=.\(.*\)$/\1/p' "$envfile" 2>/dev/null \
    | grep -vxF -f <(printf '%s\n' STICK_ENV_FILE STICK_TG_TOKEN \
        STICK_TG_ENABLED STICK_TG_ALLOWED_USERS STICK_SHELL_USER \
        STICK_WORKSPACE_ROOT STICK_REQUIRE_SANDBOX STICK_GIT_TOKEN_FILE) \
    | tr '\n' ' '; } || true)
  if [ -n "${kept// /}" ]; then
    printf '  kept the keys already in the file (names only):%s\n' \
      "$(printf ' %s' $kept)"
  fi
  if [ -z "${env_given// /}" ]; then
    printf '  no provider key was given in the environment: nothing was\n'
    printf '  overwritten, and any key already in the file is still there\n'
  fi
  # Prove it the way the SERVICE will see it: as that user, with the workspace
  # the unit gets. Probing as root without STICK_WORKSPACE_ROOT measured a box
  # the app never runs on, said no, and the install left the sandbox optional.
  # REQUIRED, ALWAYS (main 12-16): a sandbox that cannot be applied is a
  # refusal, not a fallback. A command the model wrote, running unconfined on a
  # box that also holds his keys, is worse than a command that will not run.
  set_kv STICK_REQUIRE_SANDBOX 1
  # THE REASON, NOT A SENTENCE (main 12-16): "could not be proven" alone sent
  # the next person hunting for a missing package that is installed. The probe
  # now says which of the three it was and quotes its own error.
  # THE PROOF RUNS THE WAY THE SERVICE RUNS, AND IT RUNS A JOB TOO (main 12-18).
  # Two holes, both measured on the live box rather than argued:
  #  - the proof was skipped unless `systemctl is-system-running` answered
  #    "running". A box that reports "degraded" - this one does - fell through
  #    to the no-capability path, which is the one configuration where bwrap
  #    cannot fail, so the check could not see the failure it exists for. The
  #    caps are granted whenever systemd-run can grant them, degraded or not.
  #  - the proof only asked whether a command in a turn could be sandboxed. A
  #    background job builds its own argv and execs bwrap itself, and on this
  #    box that argv carried the unit's capabilities straight into bwrap, which
  #    refused to start: every job died on its first line while the install
  #    printed "the sandbox is proven". So the proof now starts a real job
  #    through bgjob.start and requires what it printed to land in its log.
  # A proof that cannot be run in the unit's own context is not a proof of
  # anything (main 12-18): when systemd-run is on the box and this is a real
  # install, a failed proof fails the install instead of printing and leaving
  # with 0.
  SANDBOX_UNPROVEN=0
  # the no-unit proof, as the service user with the workspace the unit gets:
  # one definition, so the fallback and the no-systemd path cannot drift apart
  proof_as_user() {
    runuser -u "$USER_NAME" -- sh -c "cd $PREFIX/backend && \
         set -a; [ -f $envfile ] && . $envfile; set +a; \
         STICK_WORKSPACE_ROOT=$SHELL_WORK STICK_SHELL_USER=$SHELL_USER \
         PYTHONPATH=$PREFIX/backend exec $PREFIX/venv/bin/python \
         $proof_py $SHELL_WORK" 2>&1
  }
  proof_py=/tmp/stick-install-proof-$$.py
  ( umask 022; cat > "$proof_py" <<'PROOF'
import os, shutil, sys, tempfile, time
from stick import bgjob, shellrun

ws = sys.argv[1]
why = shellrun.sandbox_reason()
if not shellrun.bwrap_available():
    print("sandbox: " + (why or "could not run"))
    raise SystemExit(3)
print("sandbox: proven")
# OUTSIDE THE WORKSPACE, AND NOT BOUND INTO IT. A proof folder under the
# workspace is refused by the same guard that keeps the store out of a job's
# namespace (the working folder covered the data folder), and the log folder
# does not need to be reachable once the job drops: the child reports its exit
# code on its own stdout, which the parent owns.
d = tempfile.mkdtemp(prefix="stick-install-proof-")
try:
    r = bgjob.start("echo stick-job-proof", data_dir=d, cwd=ws,
                    sandbox=True, require=True)
    if r.get("refused"):
        print("job: refused: " + str(r["refused"]))
        raise SystemExit(4)
    jid = str(r.get("id") or "")
    st = {"status": "starting"}
    for _ in range(160):
        st = bgjob.status(jid, data_dir=d)
        if st.get("status") in ("finished", "gone", "stopped", "lost"):
            break
        time.sleep(0.25)
    tail = "\n".join(st.get("tail") or [])
    if st.get("status") == "finished" and "stick-job-proof" in tail:
        print("job: ok")
    else:
        print("job: " + str(st.get("status") or "?") + " exit="
              + str(st.get("exit_code")) + " said=" + (tail or "(nothing)"))
        raise SystemExit(5)
finally:
    shutil.rmtree(d, ignore_errors=True)
PROOF
  ) || die "could not write the sandbox proof script"
  chmod 0644 "$proof_py"
  proof_out=""
  proof_in_unit=0
  proof_how="without the unit's capabilities: systemd-run is not on this box"
  if [ "${STICK_NO_SYSTEMD:-0}" != "1" ] \
     && command -v systemd-run >/dev/null 2>&1; then
    # no is-system-running gate: "degraded" is a normal state on this host and
    # it is not a reason to stop asking the only question that matters
    proof_in_unit=1
    proof_how="in a transient unit carrying the unit's capabilities"
    proof_out=$(systemd-run -q --unit="stick-probe-$$" --uid="$USER_NAME" \
        --wait --pipe \
        --property=AmbientCapabilities="CAP_SETUID CAP_SETGID" \
        --property=CapabilityBoundingSet="CAP_SETUID CAP_SETGID" \
        --property=Environment=STICK_WORKSPACE_ROOT="$SHELL_WORK" \
        --property=Environment=STICK_SHELL_USER="$SHELL_USER" \
        --property=Environment=STICK_REQUIRE_SANDBOX=1 \
        --property=Environment=PYTHONPATH="$PREFIX/backend" \
        --property=WorkingDirectory="$PREFIX/backend" \
        "$PREFIX/venv/bin/python" "$proof_py" "$SHELL_WORK" 2>&1) || true
  else
    proof_out=$(proof_as_user) || true
  fi
  # A SYSTEMD-RUN THAT CANNOT REACH THE BUS IS NOT A BROKEN SANDBOX (12-19).
  # systemd-run is on PATH in containers and chroots where systemd is not PID 1
  # (this box: "System has not been booted with systemd as init system" /
  # "Failed to connect to bus: Host is down"), so the unit's own context cannot
  # be measured there at all - and the install failed on that, with a message
  # about a sandbox it had never been able to test. The no-unit path below is
  # the one written for a box with no systemd; it now gets used, and the line
  # says which proof this was.
  if [ "$proof_in_unit" = "1" ] && printf '%s\n' "$proof_out" \
      | grep -Eq 'System has not been booted with systemd|Failed to connect to bus'; then
    proof_in_unit=0
    proof_how="without the unit's capabilities: systemd-run could not reach the bus"
    proof_out=$(proof_as_user) || true
  fi
  rm -f "$proof_py"
  sandbox_why=$(printf '%s\n' "$proof_out" | sed -n 's/^sandbox: //p' | head -1)
  job_why=$(printf '%s\n' "$proof_out" | sed -n 's/^job: //p' | head -1)
  if [ "$sandbox_why" = "proven" ] && [ "$job_why" = "ok" ]; then
    printf '  the sandbox is proven as %s sees it (%s): a command runs, and a\n' \
      "$USER_NAME" "$proof_how"
    printf '  background job starts and its output lands\n'
  else
    printf '  the agent shell cannot be sandboxed as %s will see it (%s)\n' \
      "$USER_NAME" "$proof_how"
    [ -n "$sandbox_why" ] && printf '  sandbox: %s\n' "$sandbox_why"
    [ -n "$job_why" ] && printf '  background job: %s\n' "$job_why"
    printf '%s\n' "$proof_out" | sed -n 's/^/    /p'
    printf '  It is required, so a shell command is refused with that reason\n'
    printf '  instead of running unconfined: the shell is unusable until this\n'
    # NOT "nothing else about this box is wrong" (main 12-16): that claimed a
    # verdict on the whole box from a check of one thing, and on his box it
    # printed while the shell was working fine. Say what this install
    # actually knows, which is the one thing it could not prove.
    printf '  is fixed. This is the one thing the install could not prove.\n'
    [ "$proof_in_unit" = "1" ] && SANDBOX_UNPROVEN=1
  fi
  # kept so the box can update itself later, and only ever in a 0600 file the
  # service user owns: shell commands run as another user, so it is not in
  # their reach
  if [ -n "${STICK_GIT_TOKEN:-}" ]; then
    tokfile="$ETC/git-token"
    ( umask 077; printf '%s\n' "$STICK_GIT_TOKEN" > "$tokfile" )
    chmod 0600 "$tokfile"
    [ -n "$ROOT" ] || chown "$USER_NAME" "$tokfile" 2>/dev/null || true
    record "$tokfile"
    set_kv STICK_GIT_TOKEN_FILE "$tokfile"
    printf '  the git token is in %s (0600) so /update can fetch without one\n' \
      "$tokfile"
  fi
  if [ "$SHELL_OK" = "1" ]; then
    set_kv STICK_SHELL_USER "$SHELL_USER"
  fi
  # THE WORKSPACE IS A HOST PATH, AND IT IS NAMED WHETHER OR NOT THE SHELL
  # USER WORKS (main 12-16). This was inside the SHELL_OK branch, so on a box
  # where the shell user check failed the variable was never written, and the
  # app fell back to its default - which used to be the Android shared-storage
  # path. The install creates the folder either way, so the setting follows.
  if ! grep -q '^ *workspace_root:' "$ETC/config.yaml" 2>/dev/null; then
    set_kv STICK_WORKSPACE_ROOT "$SHELL_WORK"
  fi
  if ! grep -q '^STICK_TG_TOKEN=.\+' "$envfile"; then
    printf '  no bot token yet: STICK_TG_TOKEN is empty, so the preflight will stop here.\n'
    printf '  Create a bot with @BotFather, then run:\n'
    printf '    sudo STICK_TG_TOKEN=<token> STICK_TG_USER_ID=<your numeric id> bash %s\n' "$0"
  fi
  if ! grep -q '^STICK_TG_ALLOWED_USERS=.\+' "$envfile"; then
    printf '  no allowlist yet: STICK_TG_ALLOWED_USERS is empty (unknown senders are ignored).\n'
  fi
fi

# ------------------------------------- 7a. prove the separation is real
# Done here, as root, once: a claim that a user cannot read the keys is worth
# exactly as much as the check behind it.
if [ "$SHELL_OK" = "1" ] && [ -z "$ROOT" ] && command -v runuser >/dev/null 2>&1; then
  step 7/9 "the shell user cannot read what holds the keys"
  leak=""
  for p in "$envfile" "$ETC/config.yaml"; do
    [ -e "$p" ] || continue
    if runuser -u "$SHELL_USER" -- cat "$p" >/dev/null 2>&1; then
      leak="$p"
      break
    fi
  done
  if [ -z "$leak" ] && runuser -u "$SHELL_USER" -- ls "$DATADIR" \
      >/dev/null 2>&1; then
    leak="$DATADIR"
  fi
  if [ -n "$leak" ]; then
    printf '  FAIL: %s can read %s, so the separation is not real.\n' \
      "$SHELL_USER" "$leak"
    printf '  shell commands will run as %s, the user that holds the keys.\n' \
      "$USER_NAME"
    SHELL_OK=0
    sed -i '/^STICK_SHELL_USER=/d' "$envfile"
  else
    printf '  %s cannot read the env file, the config or the data dir\n' \
      "$SHELL_USER"
    if runuser -u "$SHELL_USER" -- sh -c "printf ok > '$SHELL_WORK/.probe'" \
        2>/dev/null && [ "$(cat "$SHELL_WORK/.probe" 2>/dev/null)" = "ok" ]; then
      printf '  and it can write in its own folder %s\n' "$SHELL_WORK"
      rm -f "$SHELL_WORK/.probe"
    else
      printf '  but it cannot write %s: a command that needs to write will fail\n' \
        "$SHELL_WORK"
    fi
  fi
fi

# ------------------------------------- 7b. let the box update itself
# /update runs this same installer with --upgrade, and it needs root. One
# sudoers rule, for exactly this command and no other, is how the service user
# gets it: `sudo -n` then fails at once when the rule is absent instead of
# leaving a card that cannot work.
SUDOERS="${ROOT}/etc/sudoers.d/stick-update"
if [ "$DRY" = "1" ]; then
  printf '  would write %s (one NOPASSWD rule for the upgrade)\n' "$SUDOERS"
elif [ -z "$ROOT" ]; then
  if command -v visudo >/dev/null 2>&1; then
    install -d -m 0750 "$(dirname "$SUDOERS")"
    cat > "$SUDOERS.tmp" <<SUDO
# written by stick/deploy/install.sh: /update runs the installer's own upgrade
${USER_NAME} ALL=(root) NOPASSWD: /bin/bash ${PREFIX}/deploy/install.sh --upgrade
SUDO
    if visudo -c -q -f "$SUDOERS.tmp" >/dev/null 2>&1; then
      mv "$SUDOERS.tmp" "$SUDOERS"
      chmod 0440 "$SUDOERS"
      record "$SUDOERS"
      printf '  %s may run one command as root: the upgrade (%s)\n' \
        "$USER_NAME" "$SUDOERS"
    else
      rm -f "$SUDOERS.tmp"
      printf '  the sudoers rule did not validate: /update will refuse and say\n'
      printf '  it needs root. Updating from a shell on the box still works.\n'
    fi
  else
    printf '  no visudo: not writing a sudoers rule, so /update will refuse and\n'
    printf '  say it needs root. Updating from a shell on the box still works.\n'
  fi
fi

# ----------------------------------------------------------- 7b. log rotation
step 7/9 "log rotation"
if [ -f "$PREFIX/deploy/stick.logrotate" ]; then
  run install -d -m 0755 "$LOGROTATE_DIR"
  run install -m 0644 "$PREFIX/deploy/stick.logrotate" "$LOGROTATE_DIR/stick"
  record "logrotate:$LOGROTATE_DIR/stick"
  printf '  installed /etc/logrotate.d/stick (data/log.jsonl: weekly, 4 kept)\n'
fi

# -------------------------------------------------------------- 8. the unit
step 8/9 "systemd unit + operator command"
run install -d -m 0755 "$UNIT_DIR"
run install -m 0644 "$PREFIX/deploy/stick.service" "$UNIT_DIR/stick.service"
record "$UNIT_DIR/stick.service"
if [ "$DRY" != "1" ]; then
  install -d -m 0755 "$BIN_DIR"
  cat > "$BIN_DIR/stick-ctl" <<'SH'
#!/bin/sh
# Stick operator commands: stick-ctl health | check | budget | version |
# whats-new | backups | smoke | logs | restart | doctor
set -e
cfg=/etc/stick/config.yaml
# the package lives in /opt/stick/backend and is not installed into the venv,
# so every `python -m stick` below runs from there. Without this, stick-ctl
# dies with "No module named stick" from any other directory, which is every
# directory he would run it from.
cd /opt/stick/backend || {
  echo "stick-ctl: /opt/stick/backend is missing; is Stick installed?" >&2
  exit 1
}
as_stick() {
  set -a; . /etc/stick/stick.env; set +a
  if command -v runuser >/dev/null 2>&1; then
    exec runuser -u stick -- /opt/stick/venv/bin/python -m stick "$@" "$cfg"
  fi
  exec sudo -u stick /opt/stick/venv/bin/python -m stick "$@" "$cfg"
}
case "${1:-health}" in
  health)  shift 0; as_stick --health ;;
  check)   shift 0; as_stick --check ;;
  budget)  shift 0; as_stick --budget ;;
  version) shift 0; exec /opt/stick/venv/bin/python -m stick --version ;;
  whats-new) shift 0; as_stick --whats-new ;;
  backups) shift 0; as_stick --backup-check ;;
  report)  shift 0; as_stick --status ;;
  # the checks, and with --fix the repairs that cannot lose data; --dry-run
  # lists the repairs and changes nothing. No mode before this reached them.
  doctor)  shift; as_stick --doctor "$@" ;;
  update)  shift; as_stick --update "$@" ;;
  smoke)   shift 0; as_stick --smoke ;;
  logs)    exec journalctl -u stick -f --no-pager ;;
  restart|start|stop|status) exec systemctl "$1" stick ;;
  *) echo "usage: stick-ctl health|check|report|budget|version|whats-new|backups|smoke|update|logs|restart|start|stop|status|doctor" >&2; exit 2 ;;
esac
SH
  chmod 0755 "$BIN_DIR/stick-ctl"
  record "$BIN_DIR/stick-ctl"
fi
if [ "${STICK_NO_SYSTEMD:-0}" = "1" ]; then
  # a rehearsal box has no systemd and no root: the unit file is installed
  # and checked, and step 9 starts the process the way the unit would
  printf '  rehearsal: systemd is not called here; the unit above is what a VPS runs\n'
else
  run systemctl daemon-reload
  run systemctl enable stick
fi

# ------------------------------------------------- 9. preflight, start, health
step 9/9 "preflight, start, health"
if [ "$DRY" = "1" ]; then
  printf '  would run --check, then systemctl restart stick, then --health\n'
  printf '\ninstall: dry run finished, nothing changed\n'
  exit 0
fi

if [ "${STICK_NO_SYSTEMD:-0}" = "1" ]; then
  # a rehearsal: the same three things systemd does (preflight, start, health),
  # run here instead, because this box has no systemd to run them. This is the
  # only way the last mile of the deploy gets exercised off his VPS.
  step 9/9 "preflight, start, health (rehearsal: started here, not by systemd)"
  set -a; . "$envfile"; set +a
  if ! ( cd "$PREFIX/backend" && "$PREFIX/venv/bin/python" -m stick \
        --check "$ETC/config.yaml" ); then
    printf '\ninstall: the preflight failed (above). Nothing was started.\n'
    exit 1
  fi
  # systemctl restart stops the old one first; do the same, or the new
  # process refuses to start on a lock the old one still holds
  old_pid=$(cat "$DATADIR/stick.pid" 2>/dev/null || true)
  if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
    printf '  stopping the running instance (pid %s) first\n' "$old_pid"
    kill -TERM "$old_pid" 2>/dev/null || true
    for _ in $(seq 1 60); do
      kill -0 "$old_pid" 2>/dev/null || break
      sleep 0.5
    done
  fi
  printf '  preflight ok; starting it the way the unit does\n'
  startlog="$DATA/install-start.log"
  : > "$startlog"
  # THE LOCK IS THE INSTALL'S, NOT THE SERVICE'S (main 12-16): the started
  # process inherited fd 9, so the flock was held for as long as the app ran
  # and the next install - including the first upgrade - was refused with
  # "another install is running". Closed here, so the lock ends with the
  # install and nothing else.
  # SETSID -f, NOT setsid (12-17): plain setsid leaves the app as this shell's
  # child, so the shell sat in wait() on the daemon after printing
  # "install: done" - a survivor the test could see, and the holder of
  # var/lock/stick-install.lock, so the next install refused with "another
  # install is running on this box" about an install that had finished.
  # -f makes setsid fork first, so the daemon is reparented to init and this
  # shell has nothing left to wait for.
  ( exec 9>&- ; cd "$PREFIX/backend" && setsid -f "$PREFIX/venv/bin/python" \
      -m stick "$ETC/config.yaml" >> "$startlog" 2>&1 ) || true
  up=0
  for _ in $(seq 1 120); do
    if grep -q 'stick up' "$startlog" 2>/dev/null; then up=1; break; fi
    sleep 0.5
  done
  if [ "$up" != "1" ]; then
    printf '\ninstall: it never reached "stick up". Last lines:\n\n'
    tail -40 "$startlog" || true
    exit 1
  fi
  printf '  stick up (pid %s), log %s\n' "$(cat "$DATADIR/stick.pid" 2>/dev/null || echo '?')" "$startlog"
  # HEALTH FAILS THE INSTALL (main 12-16). This ran from the installer's own
  # directory without the cd, printed "No module named stick", and the
  # "|| true" threw that away - so the install said "stick up, health" about
  # a check that never ran. An installer that reports success it did not
  # measure is worse than one with no health step at all.
  # JUDGED LIKE THE PRODUCTION PATH (12-17). This block used to fail on
  # --health's exit code, and that code is non-zero for a token Telegram
  # rejects AND for a network hiccup, so a working box with no route to
  # Telegram was called broken here while the production path below called the
  # same box finished. The two paths disagreeing about what "installed" means
  # was the defect, not either judgement on its own: both now read the same
  # three-way status - ok, degraded (up, store open, no channel: finished),
  # FAILED (the agent itself is not working: not finished).
  H=$( ( cd "$PREFIX/backend" && "$PREFIX/venv/bin/python" -m stick \
      --health "$ETC/config.yaml" ) 2>&1 || true )
  health_report "$H"
  if printf '%s' "$H" | grep -q 'status:    FAILED'; then
    printf '\ninstall: the agent started and then reported itself broken:\n' >&2
    printf '%s\n' "$H" | sed -n 's/^problem:   /  - /p' >&2
    printf 'That is a broken box, not a finished one. Log: %s\n' "$startlog" >&2
    tail -20 "$startlog" >&2 || true
    exit 1
  fi
  if printf '%s' "$H" | grep -q 'status:    ok'; then
    printf '  and a channel can reach it\n'
  elif printf '%s' "$H" | grep -q 'channel:   reachable'; then
    # THE CLOSING SENTENCE MUST NOT CONTRADICT A LINE ABOVE IT (main 12-17):
    # the degraded status printed "no channel can reach it yet" two lines under
    # "channel:   reachable (telegram getMe answered)". What the sentence says
    # about the channel now comes from the channel line, not from the status.
    printf 'install: done. The agent is up, its store opens and its channel answers,\n'
    printf 'but its own status is not clean yet:\n'
    printf '%s\n' "$H" | sed -n 's/^problem:   /  - /p'
  else
    printf 'install: done. The agent is up and its store opens, but no channel can\n'
    printf 'reach it yet:\n'
    printf '%s\n' "$H" | sed -n 's/^problem:   /  - /p'
    printf '  A bot token Telegram rejects is the usual cause. Put a working one in\n'
    printf '  %s and start it again.\n' "$ETC/stick.env"
  fi
  if ! soak_check; then
    printf '\ninstall: it passed the boot check and did not stay healthy.\n'
    exit 1
  fi
  record_migration_backup
  mark_complete
  printf '\ninstall: rehearsal run finished (preflight, start, stick up, health)\n'
  exit 0
fi

if [ "${STICK_TEST_FAST:-0}" = "1" ]; then
  # a test root: no systemd, no real service, so only the unit install and
  # the enable/restart calls are exercised (the fake systemctl records them)
  UNIT_AFTER=$(md5sum "$UNIT_DIR/stick.service" 2>/dev/null | cut -d" " -f1) || true
  ENV_AFTER=$(md5sum "$ETC/stick.env" 2>/dev/null | cut -d" " -f1) || true
  if [ "${CODE_CURRENT:-0}" = "1" ] && [ "$UNIT_BEFORE" = "$UNIT_AFTER" ] \
     && [ "$ENV_BEFORE" = "$ENV_AFTER" ] && ! must_restart_for_build; then
    # the same rule the real path uses: nothing written differs AND the process
    # is on this code, so a re-run is a no-op rather than a restart
    printf '  nothing changed: not restarting it\n'
  else
    why_restart
    run systemctl restart stick
  fi
  record_migration_backup
  mark_complete
  printf '\ninstall: test run finished (unit installed, enable + restart called)\n'
  exit 0
fi

# the preflight runs exactly as the unit will: same user, same env file, and
# the same working directory. `-m stick` imports from the current directory,
# so without the cd it fails "No module named stick" on a box where the unit
# itself starts fine.
set -a; . "$envfile"; set +a
if ! ( cd "$PREFIX/backend" && runuser -u "$USER_NAME" -- \
      "$PREFIX/venv/bin/python" -m stick --check "$ETC/config.yaml" ); then
  printf '\ninstall: the preflight failed (above). Nothing was started.\n'
  printf 'Fix %s or %s, then re-run this script.\n' "$ETC/config.yaml" "$envfile"
  exit 1
fi

# only lines this boot wrote count: the journal still holds every earlier
# "stick up", and grepping it returned at once on a box that had been installed
# before, so health ran against a process that had not started yet.
T0=$(date +%s)
RESTARTED=0
UNIT_AFTER=$(md5sum "$UNIT_DIR/stick.service" 2>/dev/null | cut -d" " -f1) || true
ENV_AFTER=$(md5sum "$ETC/stick.env" 2>/dev/null | cut -d" " -f1) || true
if [ "${CODE_CURRENT:-0}" = "1" ] && [ "$UNIT_BEFORE" = "$UNIT_AFTER" ] \
   && [ "$ENV_BEFORE" = "$ENV_AFTER" ] && ! must_restart_for_build \
   && systemctl is-active --quiet stick 2>/dev/null; then
  # NOTHING CHANGED AND IT IS RUNNING: the install is a no-op, and a restart
  # would be a real interruption to a working agent for no gain. The box was
  # still checked - preflight above, health below - so "no-op" means proven,
  # not skipped.
  printf '  nothing changed and the service is running this code: not restarting it\n'
else
  why_restart
  systemctl restart stick
  RESTARTED=1
fi
if [ "$RESTARTED" = "0" ]; then
  # This was not restarted, so it cannot write a new boot line. Confirm it is
  # still active with the cheap systemd check and skip the restart-only poll.
  if ! systemctl is-active --quiet stick 2>/dev/null; then
    printf '\ninstall: the service was not restarted and is no longer active.\n' >&2
    exit 1
  fi
  printf '  service is still active; boot wait skipped because it was not restarted\n'
else
printf '  started; waiting for the long poll (it gives up after two minutes of\n'
printf '  silence; a cold boot on a thin network can take a while)\n'
# A boot that is working but slow is not a failure; a boot that has said
# nothing for two minutes is. So the clock is reset by every new line the
# service writes, and the wait gives up on silence rather than on a total the
# box was always going to exceed: the cold boot on the proof box took three and
# a half minutes, which no fixed window I pick will be right about.
up=0
seen=""
quiet=0
elapsed=0
QUIET_MAX=${STICK_UP_QUIET:-120}      # seconds of silence before giving up
HARD_MAX=${STICK_UP_MAX:-900}         # a ceiling, for a crash loop that talks
last=""
while [ "$elapsed" -lt "$HARD_MAX" ]; do
  log=$(journalctl -u stick --since "@$T0" --no-pager -n 200 2>/dev/null || true)
  if printf '%s' "$log" | grep -q 'stick up'; then up=1; break; fi
  if [ "$log" != "$seen" ]; then
    seen="$log"
    quiet=0
    last=$(printf '%s\n' "$log" | tail -1)
  else
    quiet=$((quiet + 1))
  fi
  if [ "$quiet" -ge "$QUIET_MAX" ]; then break; fi
  if ! systemctl is-active --quiet stick; then break; fi
  if [ $((elapsed % 30)) -eq 0 ] && [ "$elapsed" -gt 0 ]; then
    printf '  still booting: %ss in, last line: %s\n' "$elapsed" "${last:-none}"
  fi
  sleep 1
  elapsed=$((elapsed + 1))
done
if [ "$up" != "1" ]; then
  # An empty "Last lines:" after a long wait tells the person nothing, and it
  # happened on a real box: the journal had nothing for the unit, so the old
  # message printed a header and then silence. Say what was actually read.
  if [ "$quiet" -ge "$QUIET_MAX" ]; then
    printf '\ninstall: the service went quiet. Nothing new for %ss after %ss.\n' \
      "$quiet" "$elapsed"
  else
    printf '\ninstall: the service was still starting after %ss, and never\n' "$elapsed"
    printf 'reached "stick up".\n'
  fi
  printf 'That line is the long poll starting, and without it nothing answers him.\n'
  printf '\nthe unit, as systemd sees it:\n'
  systemctl status stick --no-pager -l 2>&1 | tail -12 || true
  _log=$(journalctl -u stick --no-pager -n 60 2>&1 || true)
  if [ -z "$_log" ] && [ -f "$DATADIR/log.jsonl" ]; then
    _log=$(tail -n 40 "$DATADIR/log.jsonl" 2>&1 || true)
    _src="the app's own $DATADIR/log.jsonl"
  else
    _src="journalctl -u stick"
  fi
  printf '\nthe last lines the service wrote (read from %s):\n' "$_src"
  if [ -z "$_log" ]; then
    printf '  (nothing: the journal has no lines for stick and the app wrote no\n'
    printf '  log.jsonl, so it either never started or it stopped before its\n'
    printf '  first line. systemctl status above is all there is.)\n'
  else
    printf '%s\n' "$_log"
  fi
  printf '\nfix what is above and run this command again: the code, the venv and\n'
  printf 'his data are kept, and it continues from here.\n'
  exit 1
fi
fi
record_migration_backup || true

# The install is judged on whether the agent is up with its store open, not on
# whether a channel can reach it. A bot token Telegram rejects is his to
# replace, and failing the install for it reported a working box as broken.
H=$( ( cd "$PREFIX/backend" && "$PREFIX/venv/bin/python" -m stick \
    --health "$ETC/config.yaml" ) 2>&1 || true )
health_report "$H"
if printf '%s' "$H" | grep -q 'process:   up' \
   && printf '%s' "$H" | grep -q 'store:     opens'; then
  # AND STILL, A MINUTE LATER (main 12-16): the same read that just passed is
  # taken again after a wait, because a service that answers once can wedge
  # and nothing here would have noticed.
  # the unit's output goes to the journal, not to a file here
  startlog=""
  if ! soak_check; then
    printf '\ninstall: the service is up and did not stay healthy.\n' >&2
    exit 1
  fi
  # THE STATUS IS JUDGED AFTER THE PULSE, NOT BEFORE IT (main 12-17): the first
  # health read can land before the app writes its first pulse, so a healthy box
  # read as "up 0s and has not written a pulse yet", took the degraded path, and
  # skipped the install check entirely - the deploy then told the world "no
  # channel can reach it yet" about a box that had one. The soak has now seen
  # the pulse move twice, so the reading the decision is made on is taken here.
  H=$( ( cd "$PREFIX/backend" && "$PREFIX/venv/bin/python" -m stick \
      --health "$ETC/config.yaml" ) 2>&1 || true )
  health_report "$H"

  # THE INSTALL PROVES ITSELF (main 12-16): a process that started and a
  # health read that answered do not show that he can talk to it. One real
  # message goes through the agent's own channel, and the turn it starts has
  # to reach the agent's own record as answered - otherwise this is not a
  # finished install, and it says why. A channel he must replace is the one
  # case that still finishes, because the health line above already said so.
  if printf '%s' "$H" | grep -q 'status:    ok'; then
    if ! ( cd "$PREFIX/backend" && runuser -u "$USER_NAME" -- \
          "$PREFIX/venv/bin/python" -m stick --install-check \
          "$ETC/config.yaml" ); then
      printf '\ninstall: the agent is running but could not answer a real message.\n' >&2
      printf 'That is not a finished install: he would send something and hear\n' >&2
      printf 'nothing. The reason is above.\n' >&2
      exit 1
    fi
  fi
  mark_complete
  printf '\n== Stick is running\n'
  if printf '%s' "$H" | grep -q 'status:    ok'; then
    printf 'install: done, and a channel can reach it.\n'
  elif printf '%s' "$H" | grep -q 'status:    FAILED'; then
    # A FAILED HEALTH IS NOT A FINISHED INSTALL (main 12-16): every status
    # that was not "ok" fell into the sentence below, so a box whose process
    # was down or whose store would not open was told "the agent is up and
    # its store opens" - two claims that were false - and the install exited
    # 0. Degraded is the case that sentence is for: up, store open, no
    # channel yet. FAILED means the agent itself is not working.
    printf '\ninstall: the agent started and then reported itself broken:\n' >&2
    printf '%s\n' "$H" | sed -n 's/^problem:   /  - /p' >&2
    printf 'Fix what is above and run this command again: the code, the venv and\n' >&2
    printf 'his data are kept, and it continues from there.\n' >&2
    exit 1
  elif printf '%s' "$H" | grep -q 'channel:   reachable'; then
    # SAME RULE AS THE REHEARSAL PATH (main 12-17): the channel sentence follows
    # the channel line. A degraded status with a reachable channel is named as
    # what it is, and the problems are printed either way.
    printf 'install: done. The agent is up, its store opens and its channel answers,\n'
    printf 'but its own status is not clean yet:\n'
    printf '%s\n' "$H" | sed -n 's/^problem:   /  - /p'
  else
    printf 'install: done. The agent is up and its store opens, but no channel can\n'
    printf 'reach it yet:\n'
    printf '%s\n' "$H" | sed -n 's/^problem:   /  - /p'
    printf '  A bot token Telegram rejects is the usual cause. Put a working one in\n'
    printf '  %s and restart it: systemctl restart stick\n' "$ETC/stick.env"
  fi
  finish 0
fi
printf '\ninstall: the service is running but health cannot see it:\n' >&2
printf '%s\n' "$H" >&2
exit 1
cat <<EOF

Next:
  logs     stick-ctl logs
  health   stick-ctl health
  smoke    stick-ctl smoke        (fake token, mocked model: proves the path)
  restart  stick-ctl restart
  update   sudo bash $PREFIX/deploy/install.sh --secrets /root/stick-secrets

Message the bot on Telegram from the allowed account to use it.
EOF
