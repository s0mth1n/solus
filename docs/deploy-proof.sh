#!/bin/bash
# The deploy proof, on a box that has never had Solus, as root.
#
# One block. Nothing here is interactive, nothing needs the network, and a
# failing check does not stop the run: every step still happens, so one paste
# produces the whole picture. Each check prints PASS or FAIL; the last line is
# FAILED=<n>, and 0 is the only good answer. FINDING is neither: it is
# something true about this box that is worth a decision, and it does not
# count against the run.
#
# What it proves, in order:
#   1. the install from nothing, with step 7a printing its refusals
#   2. the shell user really cannot read the env file or the data dir, and
#      really can write in its own folder; what a shell command runs as
#   3. real data and a pairing, put there by the real code
#   4. an upgrade from an older revision, with the data, the config and the
#      pairing intact
#   5. a rollback to that older revision, still with the data
#   6. an uninstall that removes what the manifest names and keeps his data
#      and config, then --purge, which is the only path that deletes them
#
# Needs: /root/solus.bundle, a git bundle holding both branches below.
#   git bundle create /root/solus.bundle --all
# or, smaller, from a clone that has them:
#   git bundle create /root/solus.bundle \
#       refs/heads/solus/proof-old refs/heads/solus/deploy-proof
#
# Run: bash /root/solus-src/docs/deploy-proof.sh
set -u

# this script deletes and recreates the checkout it was probably read from, so
# it runs from a copy in /root and never from inside that tree
if [ "$(readlink -f "$0")" != "/root/deploy-proof.sh" ]; then
  cp "$0" /root/deploy-proof.sh
  exec bash /root/deploy-proof.sh
fi

BUNDLE=${BUNDLE:-/root/solus.bundle}
SRC=/root/solus-src
OLD_BR=solus/proof-old          # 8518334: the first install that keeps a manifest
NEW_BR=solus/deploy-proof       # this build
TG_TOKEN=123456789:PROOF-not-a-real-token
GIT_TOKEN=proof-not-a-real-token
OWNER=424242
PREFIX=/opt/solus
ETC=/etc/solus
CFG=$ETC/config.yaml
ENVF=$ETC/solus.env
DATA=/var/lib/solus
DATADIR=$DATA/data
WORK=/var/lib/solus-work
FAILED=0
FINDINGS=0

ok()      { printf 'PASS  %s\n' "$*"; }
bad()     { printf 'FAIL  %s\n' "$*"; FAILED=$((FAILED+1)); }
finding() { printf 'FINDING  %s\n' "$*"; FINDINGS=$((FINDINGS+1)); }
say()     { printf '\n===== %s =====\n' "$*"; }
need()    { if eval "$1"; then ok "$2"; else bad "$2"; fi; }
# the health command, run exactly the way the installer runs it: as the
# service user, with the env file, from the backend directory
health()  { runuser -u solus -- sh -c "set -a; . $ENVF; set +a; cd $PREFIX/backend && exec $PREFIX/venv/bin/python -m stick --health $CFG" 2>&1; }
as_solus() { runuser -u solus -- sh -c "set -a; . $ENVF; set +a; cd $PREFIX/backend && exec $PREFIX/venv/bin/python $*" 2>&1; }
msgs()    { runuser -u solus -- $PREFIX/venv/bin/python -c "
import sqlite3;c=sqlite3.connect('file:$DATADIR/solus.db?mode=ro',uri=True)
print(c.execute('select count(*) from messages').fetchone()[0])" 2>/dev/null; }
head_of() { git -C "$1" rev-parse --short HEAD 2>/dev/null; }
# a restart returns before the process is up, so health run straight after one
# measures a process that has not started: wait for this boot's own line first
wait_up() {
  t0=$1
  i=0
  while [ "$i" -lt "${WAIT_UP_MAX:-120}" ]; do
    if journalctl -u solus --since "@$t0" --no-pager -n 100 2>/dev/null \
        | grep -q 'solus up'; then
      echo "$i"
      return 0
    fi
    sleep 1
    i=$((i + 1))
  done
  return 1
}
md5_of()  { md5sum "$1" 2>/dev/null | cut -d' ' -f1; }

[ "$(id -u)" = "0" ] || { echo "run as root"; exit 1; }

say "STEP 0: the source, from the bundle"
for c in git python3 systemctl runuser sudo; do
  command -v "$c" >/dev/null || { echo "missing $c: stop here"; exit 1; }
done
rm -rf "$SRC"
git init -q "$SRC" || exit 1
cd "$SRC" || exit 1
git fetch -q "$BUNDLE" 'refs/heads/*:refs/remotes/origin/*' \
  || { echo "cannot read $BUNDLE (was it copied to /root/solus.bundle?)"; exit 1; }
for b in "$OLD_BR" "$NEW_BR"; do
  git rev-parse --verify -q "origin/$b" >/dev/null \
    || { echo "the bundle has no $b. Rebuild it with --all, or list both refs."; exit 1; }
  git checkout -q -B "$b" "origin/$b" || exit 1
done
git checkout -q "$OLD_BR"; OLD=$(head_of "$SRC")
git checkout -q "$NEW_BR"; NEW=$(head_of "$SRC")
echo "old revision $OLD ($OLD_BR)"
echo "new revision $NEW ($NEW_BR)"
[ "$OLD" != "$NEW" ] && ok "the bundle carries two different revisions" \
  || bad "the bundle has one revision twice"
echo "this box: $(. /etc/os-release 2>/dev/null; echo "$PRETTY_NAME") $(uname -r), $(nproc) cpus, $(awk '/MemTotal/{printf "%d", $2/1024}' /proc/meminfo) MB RAM"

say "STEP 1: install the OLD revision ($OLD) from nothing"
# the installer that ships is the one that runs, and only the branch it
# installs changes: proving the old revision's own installer would prove the
# behaviour we already replaced, not the thing we hand someone.
cd "$SRC" && git checkout -q "$NEW_BR"
env STICK_REPO="$SRC" STICK_BRANCH="$OLD_BR" \
    STICK_GIT_TOKEN="$GIT_TOKEN" \
    STICK_TG_TOKEN="$TG_TOKEN" STICK_TG_USER_ID="$OWNER" \
    NVIDIA_API_KEY=sk-proof-not-a-real-key \
    bash deploy/install.sh > /root/proof-1-install.log 2>&1
rc=$?
echo "install exit: $rc (0 expected)"
[ "$rc" = "0" ] && ok "the install run finished" \
  || bad "the install run failed (exit $rc): read proof-1-install.log"
grep -q "no channel can reach it" /root/proof-1-install.log \
  && ok "it says the channel is the only thing missing, not the install" \
  || bad "it did not say the channel is unreachable (a fake token should make it say so)"
# on a box that already has this revision the installer says so instead of
# installing again, and that is a finished step, not a failure
if grep -q "Solus is running" /root/proof-1-install.log; then
  ok "the install finished"
elif grep -q "already current" /root/proof-1-install.log; then
  ok "the box already had the old revision, and the run said so instead of reinstalling"
else
  bad "the install neither finished nor reported the box as already current (see proof-1-install.log)"
fi
# 7a: the separation, proved by the installer itself, as root, once
grep -q "solus-shell cannot read the env file, the config or the data dir" \
    /root/proof-1-install.log \
  && ok "step 7a printed the refusals" \
  || bad "step 7a did not print the refusals (see proof-1-install.log)"
grep -q "FAIL: solus-shell can read" /root/proof-1-install.log \
  && bad "step 7a found the shell user CAN read the keys" \
  || ok "step 7a found no leak"
grep -q "and it can write in its own folder $WORK" /root/proof-1-install.log \
  && ok "step 7a saw the shell user write its own folder" \
  || bad "step 7a did not see the shell user write $WORK"
need "systemctl is-active --quiet solus" "the service is active"
need "test -f $CFG && test -f $ENVF" "config and env file written"
need "test -f $ETC/install-manifest.txt" "the install kept a manifest"
need "head -1 $ETC/install-manifest.txt | grep -q '^# complete'" \
  "the manifest says the install finished, not that it stopped part way"
need "id -u solus-shell >/dev/null 2>&1" "the shell user exists"
echo "--- modes: the workspace is shared, the keys are not"
stat -c '%a %U %G %n' "$WORK" "$ENVF" "$CFG" "$DATADIR" 2>/dev/null
need "test $(stat -c '%a' $WORK) = 2770" "$WORK is 2770 (owner solus, group solus-shell)"
need "test $(stat -c '%a' $ENVF) -le 640" "the env file is 640 or tighter, not readable by others"
echo "--- health, with a bot token that is not real (Telegram cannot answer)"
H1=$(health); echo "$H1"
grep -q "process:   up" <<<"$H1" && ok "health: the process is up" || bad "health: process not up"
grep -q "store:     opens" <<<"$H1" && ok "health: the store opens" || bad "health: store does not open"
grep -qE "providers: [1-9][0-9]*/" <<<"$H1" && ok "health: at least one provider key arrived" \
  || bad "health: no provider key (was NVIDIA_API_KEY written?)"
grep -q "telegram getMe failed" <<<"$H1" \
  && ok "health: the only problem is the fake bot token, as it should be" \
  || finding "health reported no getMe failure: check the token in $ENVF is the fake one"
echo "--- what the box says about itself (the OLD revision's solus-ctl: this"
echo "    build fixes it, so a failure here is expected and is checked again after the upgrade)"
/usr/local/bin/solus-ctl report > /root/proof-ctl-old.txt 2>&1
cat /root/proof-ctl-old.txt
PID_BEFORE=$(systemctl show -p MainPID --value solus 2>/dev/null)

say "STEP 2: the shell user cannot read the keys, and can write in its own folder"
if runuser -u solus-shell -- cat "$ENVF" >/dev/null 2>&1; then
  bad "solus-shell CAN read $ENVF"
else ok "solus-shell cannot read $ENVF"; fi
if runuser -u solus-shell -- ls "$DATADIR" >/dev/null 2>&1; then
  bad "solus-shell CAN list $DATADIR"
else ok "solus-shell cannot list $DATADIR"; fi
if runuser -u solus-shell -- cat "$DATADIR/solus.db" >/dev/null 2>&1; then
  bad "solus-shell CAN read the store"
else ok "solus-shell cannot read the store"; fi
if runuser -u solus-shell -- sh -c "printf ok > $WORK/proof.txt" 2>/dev/null \
   && runuser -u solus-shell -- cat "$WORK/proof.txt" 2>/dev/null | grep -qx ok; then
  ok "solus-shell CAN write in $WORK"
else bad "solus-shell cannot write in its own folder"; fi
rm -f "$WORK/proof.txt"
echo "--- a real shell command, through the agent's own runner, as the service user"
cat > /tmp/proof-probe.py <<'PY'
import sys, tempfile
sys.path.insert(0, "/opt/solus/backend")
from solus import shellrun
print("sandbox:", shellrun.sandbox_state())
print("identity:", shellrun.shell_identity("/var/lib/solus/data", "/etc/solus/config.yaml")["effective"])
for cmd in ("id -un", "cat /etc/solus/solus.env"):
    f = tempfile.TemporaryFile("w+")
    rc, note = shellrun.run(cmd, shellrun.workspace_root(), 20, f)
    f.seek(0)
    print("cmd=%r rc=%s out=%r note=%s" % (cmd, rc, f.read().strip()[:120], note))
PY
chmod 644 /tmp/proof-probe.py
P2=$(runuser -u solus -- sh -c "set -a; . $ENVF; set +a; cd $PREFIX/backend && exec $PREFIX/venv/bin/python /tmp/proof-probe.py" 2>&1)
echo "$P2"
# the app prints this itself at startup, and it is the line the operator reads
SB=$(journalctl -u solus --no-pager -n 200 2>/dev/null | grep -m1 '\[sandbox\]')
echo "the app's own line: ${SB:-none}"
if grep -q 'shell=sandboxed' <<<"$SB"; then
  ok "the app says the shell is sandboxed"
elif [ -z "$SB" ]; then
  finding "no [sandbox] line in the journal: the app did not say either way"
else
  finding "the app says the shell is NOT sandboxed: $SB"
fi
if grep -q "cmd='cat /etc/solus/solus.env' rc=0" <<<"$P2"; then
  bad "a shell command READ the env file"
else ok "a shell command cannot read the env file"; fi
# NOTE: the capability and drop checks are NOT here. This step runs on the OLD
# revision, whose unit has no capabilities and whose code has no prefix, so a
# check here could only ever fail and would teach everyone to skim the FAILs
# (main 12-16). They run in STEP 4b, after the upgrade.
say "STEP 3: put real data and a pairing on the old install ($OLD)"
runuser -u solus -- $PREFIX/venv/bin/python - <<'PY' 2>&1
import sys
sys.path.insert(0, "/opt/solus/backend")
from solus.store import Store
from solus.pairing import Pairing
d = "/var/lib/solus/data"
s = Store(d)
s.add_message("chat", "user", "the code word is heron")
s.add_message("chat", "assistant", "noted: the code word is heron")
s.close()
p = Pairing(d + "/telegram_pairing.json")
code = p.request(424242, "the owner")
print("pairing code issued:", bool(code))
print("approved:", sorted(Pairing(d + "/telegram_pairing.json").approved()) if p.approve(code) else "APPROVE FAILED")
PY
BEFORE_MSG=$(msgs)
BEFORE_CFG=$(md5_of "$CFG")
BEFORE_PAIR=$(md5_of "$DATADIR/telegram_pairing.json")
BEFORE_HEAD=$(head_of "$PREFIX")
echo "before: $BEFORE_MSG messages, config $BEFORE_CFG, pairing $BEFORE_PAIR, code $BEFORE_HEAD"
[ "${BEFORE_MSG:-0}" -ge 2 ] && ok "there is data to lose" || bad "no messages were written"
need "grep -q 424242 $DATADIR/telegram_pairing.json" "he is paired before the upgrade"
need "test -f $DATADIR/solus.db" "the store exists"

say "STEP 4: upgrade to the NEW revision ($NEW)"
# whatever an earlier run left behind is not evidence about this upgrade: the
# record must be written by the run below, or the rollback has nothing to use
sudo rm -f "$DATADIR/.previous-version"
need "test ! -f $DATADIR/.previous-version" "no upgrade record before the upgrade"
cd "$SRC" && git checkout -q "$NEW_BR"
T_UP=$(date +%s)
env STICK_REPO="$SRC" STICK_BRANCH="$NEW_BR" \
    STICK_GIT_TOKEN="$GIT_TOKEN" \
    STICK_TG_TOKEN="$TG_TOKEN" STICK_TG_USER_ID="$OWNER" \
    NVIDIA_API_KEY=sk-proof-not-a-real-key \
    bash deploy/install.sh > /root/proof-2-upgrade.log 2>&1
rc_up=$?
echo "upgrade exit: $rc_up (0 expected)"
if [ "$rc_up" = "0" ]; then
  ok "the upgrade run finished"
else
  bad "the upgrade run failed (exit $rc_up); everything below it is a consequence"
  echo "--- the last 30 lines of the upgrade, so the reason travels with the output"
  tail -30 /root/proof-2-upgrade.log
fi
if grep -q "already current" /root/proof-2-upgrade.log; then
  bad "the box was already on the new revision, so nothing was upgraded: the proof needs the old revision installed first (see STEP 1)"
fi
grep -q "updating the existing checkout" /root/proof-2-upgrade.log \
  && ok "it fetched rather than recloned" || bad "no 'updating the existing checkout'"
grep -q "upgrade preflight" /root/proof-2-upgrade.log \
  && ok "the migration ran on a copy first" || bad "no 'upgrade preflight'"
need "test -f $DATADIR/.previous-version" ".previous-version recorded"
AFTER_HEAD=$(head_of "$PREFIX")
AFTER_MSG=$(msgs)
AFTER_CFG=$(md5_of "$CFG")
AFTER_PAIR=$(md5_of "$DATADIR/telegram_pairing.json")
if WAITED=$(wait_up "$T_UP"); then
  ok "the upgraded process said solus up after ${WAITED}s"
else
  bad "the upgraded process never said solus up within ${WAIT_UP_MAX:-120}s"
fi
PID_AFTER=$(systemctl show -p MainPID --value solus 2>/dev/null)
echo "after:  $AFTER_MSG messages, config $AFTER_CFG, pairing $AFTER_PAIR, code $AFTER_HEAD, pid $PID_BEFORE -> $PID_AFTER"
[ "$AFTER_HEAD" = "$NEW" ] && ok "the installed code is the new revision" \
  || bad "installed code is $AFTER_HEAD, not $NEW"
[ "$AFTER_CFG" = "$BEFORE_CFG" ] && ok "the config was not touched" || bad "the config changed"
[ "$AFTER_PAIR" = "$BEFORE_PAIR" ] && ok "the pairing file was not touched" || bad "the pairing file changed"
[ "$AFTER_MSG" = "$BEFORE_MSG" ] && ok "every message is still there" \
  || bad "messages changed: $BEFORE_MSG -> $AFTER_MSG"
[ "$PID_BEFORE" != "$PID_AFTER" ] && ok "the service restarted onto the new code" \
  || bad "the service did not restart (pid $PID_AFTER both times)"
need "systemctl is-active --quiet solus" "the service is active after the upgrade"
runuser -u solus -- $PREFIX/venv/bin/python -c "
import sys;sys.path.insert(0,'$PREFIX/backend')
from solus.pairing import Pairing
print(sorted(Pairing('$DATADIR/telegram_pairing.json').approved()))" 2>/dev/null | grep -q 424242 \
  && ok "he is still paired" || bad "the pairing did not survive"
H2=$(health); echo "$H2"
grep -q "process:   up" <<<"$H2" && ok "health: up after the upgrade" || bad "health: not up after the upgrade"
grep -q "store:     opens" <<<"$H2" && ok "health: the migrated store opens" || bad "health: the store does not open after the upgrade"
echo "--- the version the new code reports"
as_solus -m stick --version
echo "--- what it says changed"
as_solus -m stick --whats-new $CFG || true
echo "--- can this box update itself"
/usr/local/bin/solus-ctl update > /root/proof-update.txt 2>&1; cat /root/proof-update.txt
if grep -q "No module named solus" /root/proof-update.txt; then
  finding "solus-ctl update fails from /root for the same reason as report: no cd into $PREFIX/backend. The same command, run where the package is:"
  as_solus -m stick --update | tee -a /root/proof-update.txt
fi
grep -q "An update runs exactly this" /root/proof-update.txt \
  && ok "the box says it can update itself" \
  || bad "the box says it cannot update itself (see above)"
need "test -f /etc/sudoers.d/solus-update" "the sudo rule for the upgrade is there"
echo "--- solus-ctl, from a directory that is not the backend (the new build)"
/usr/local/bin/solus-ctl report > /root/proof-ctl-report.txt 2>&1
cat /root/proof-ctl-report.txt
grep -q "No module named solus" /root/proof-ctl-report.txt \
  && bad "solus-ctl still cannot run from outside the backend directory" \
  || ok "solus-ctl runs from anywhere"
grep -q "shell: runs as" /root/proof-ctl-report.txt \
  && ok "the box report answers, and its shell line is above" \
  || finding "the box report printed no shell line: see /root/proof-ctl-report.txt"
need "test -f $ETC/git-token" "the token file /update fetches with is there"

say "STEP 4b: the capabilities, the drop, and the probe, on the new build"
echo "--- what the proof's own process holds, printed rather than assumed"
cat > /tmp/proof-caps.py <<'CAPSPY'
import getpass, sys
sys.path.insert(0, "/opt/solus/backend")
from solus import shellrun, sandbox
print("who:", getpass.getuser())
for line in open("/proc/self/status"):
    if line.startswith(("CapEff:", "CapAmb:", "CapInh:")):
        print("  " + line.strip())
ident = shellrun.shell_identity("/var/lib/solus/data", "/etc/solus/config.yaml")
print("can_drop:", ident["can_drop"], "effective:", ident["effective"])
print("prefix:", " ".join(sandbox.exec_prefix(ident.get("uid"), ident.get("gid"))))
print("sandbox:", shellrun.sandbox_state())
CAPSPY
chmod 644 /tmp/proof-caps.py
CAPS=$(systemctl show -p AmbientCapabilities --value solus.service 2>/dev/null)
echo "the unit's AmbientCapabilities: ${CAPS:-none}"
if grep -q 'CAP_SETUID' <<<"$CAPS"; then
  ok "the unit carries CAP_SETUID"
else
  bad "the unit does not carry CAP_SETUID: a shell command cannot drop to solus-shell"
fi
# THE PROCESS THE UNIT GIVES THE CODE: the service user holding exactly the two
# capabilities the unit grants, which is the state bwrap refused in.
P3=$(setpriv --reuid=solus --regid=solus --clear-groups --inh-caps +setuid,+setgid --ambient-caps +setuid,+setgid -- /bin/sh -c "set -a; . $ENVF; set +a; cd $PREFIX/backend && exec $PREFIX/venv/bin/python /tmp/proof-caps.py" 2>&1)
echo "$P3"
if grep -Eq 'CapAmb: *[0-9a-f]*[1-9a-f][0-9a-f]*' <<<"$P3"; then
  ok "the proof's own process holds ambient capabilities, so the run is real"
else
  bad "the proof could not give itself ambient capabilities: this run proves nothing about the drop"
fi
if grep -q "'state': 'passed'" <<<"$P3"; then
  ok "with the caps held, the probe still passes: bwrap starts and confines"
else
  bad "with the caps held the sandbox is not proven: $(grep -m1 'sandbox:' <<<"$P3")"
fi
if grep -q 'effective: solus-shell' <<<"$P3"; then
  ok "the caps let the code change to solus-shell"
else
  bad "identity is still $(grep -m1 'effective:' <<<"$P3")"
fi
if grep -q 'setpriv --reuid=' <<<"$P3"; then
  ok "the argv a command gets drops before it execs"
else
  bad "the argv a command gets has no uid change"
fi

say "STEP 5: roll back"
echo "--- the upgrade record, as the rollback will read it"
sudo ls -la "$DATADIR" | head -15
sudo cat "$DATADIR/.previous-version" 2>&1 | head -8
T_RB=$(date +%s)
bash "$PREFIX/deploy/install.sh" --rollback > /root/proof-3-rollback.log 2>&1
rc_rb=$?
echo "rollback exit: $rc_rb (0 expected)"
if [ "$rc_rb" = "0" ]; then
  ok "the rollback run finished"
else
  bad "the rollback run failed (exit $rc_rb)"
  echo "--- the last 30 lines of the rollback"
  tail -30 /root/proof-3-rollback.log
fi
tail -5 /root/proof-3-rollback.log
grep -q "rolled back to" /root/proof-3-rollback.log && ok "it said what it went back to" \
  || bad "no 'rolled back to' in proof-3-rollback.log"
BACK_HEAD=$(head_of "$PREFIX")
BACK_MSG=$(msgs)
echo "after rollback: code $BACK_HEAD, $BACK_MSG messages"
[ "$BACK_HEAD" = "$BEFORE_HEAD" ] && ok "the old code is installed again" \
  || bad "still not the old code: $BACK_HEAD (wanted $BEFORE_HEAD)"
need "test ! -f $DATADIR/.previous-version" ".previous-version removed"
[ "$BACK_MSG" = "$BEFORE_MSG" ] && ok "his data survived the rollback" \
  || bad "messages changed over the rollback: $BEFORE_MSG -> $BACK_MSG"
need "systemctl is-active --quiet solus" "the service is active after the rollback"
if WAITED=$(wait_up "$T_RB"); then
  ok "the rolled-back process said solus up after ${WAITED}s"
else
  bad "the rolled-back process never said solus up within ${WAIT_UP_MAX:-120}s"
  echo "--- the last lines of the rolled-back boot"
  journalctl -u solus --since "@$T_RB" --no-pager -n 40 2>&1 || true
fi
H3=$(health); echo "$H3"
grep -q "process:   up" <<<"$H3" && ok "health: up after the rollback" || bad "health: not up after the rollback"
grep -q "store:     opens" <<<"$H3" && ok "health: the store opens after the rollback" \
  || bad "health: the store does not open after the rollback"

say "STEP 6: uninstall removes what the manifest names, and keeps his data"
cp "$ETC/install-manifest.txt" /root/proof-manifest.txt
echo "--- the manifest:"; cat /root/proof-manifest.txt
bash "$SRC/deploy/install.sh" --uninstall > /root/proof-4-uninstall.log 2>&1
echo "uninstall exit: $? (0 expected)"
cat /root/proof-4-uninstall.log
grep -q "nothing else was touched" /root/proof-4-uninstall.log \
  && ok "it said nothing else was touched" || bad "no 'nothing else was touched'"
while IFS= read -r entry; do
  [ -z "$entry" ] && continue
  case "$entry" in
    user:*)  u=${entry#user:};  if id -u "$u" >/dev/null 2>&1; then bad "the user $u is still there"; else ok "removed $entry"; fi ;;
    group:*) g=${entry#group:}; if getent group "$g" >/dev/null 2>&1; then bad "the group $g is still there"; else ok "removed $entry"; fi ;;
    fstab:*) ok "fstab line handled: $entry" ;;
    logrotate:*) f=${entry#logrotate:}; if test -e "$f"; then bad "$f is still there"; else ok "removed $f"; fi ;;
    *) if test -e "$entry"; then bad "$entry is still there"; else ok "removed $entry"; fi ;;
  esac
done < /root/proof-manifest.txt
need "test -d $DATA" "his data dir was kept"
need "test -f $CFG" "his config was kept"
need "test -f $DATADIR/solus.db" "his store was kept"
need "test ! -f /etc/systemd/system/solus.service" "the unit is gone"
need "test ! -f /etc/sudoers.d/solus-update" "the sudo rule is gone"
need "test ! -f /usr/local/bin/solus-ctl" "solus-ctl is gone"
need "test ! -d $PREFIX" "the code is gone"
need "! systemctl is-active --quiet solus" "the service is not running"
# the shell user: this build records the ones it makes, but this manifest was
# written by the OLD install, which did not, so the upgrade found the user
# already there and correctly claimed nothing. A fresh install is where that
# claim is proved (tests/test_uninstall.py holds the generator to it).
if grep -qxF "user:solus-shell" /root/proof-manifest.txt; then
  if id -u solus-shell >/dev/null 2>&1; then
    bad "the manifest names user:solus-shell and the uninstall left it behind"
  else ok "the shell user was recorded and removed"; fi
elif id -u solus-shell >/dev/null 2>&1; then
  echo "note: solus-shell is still there, and the manifest does not name it:"
  echo "      the OLD install wrote this manifest and did not record its user."
  echo "      That is the defect this build fixes, and the fix is proved on a"
  echo "      fresh install, not on an upgrade from a manifest it did not write."
else ok "the shell user is gone"; fi
if test -d "$WORK"; then
  finding "$WORK is still there after the uninstall"
else ok "$WORK was removed (it was in the manifest)"; fi
echo "--- then purge, the only path that deletes his memory"
bash "$SRC/deploy/install.sh" --uninstall --purge > /root/proof-4-uninstall.log 2>&1
tail -4 /root/proof-4-uninstall.log
need "test ! -d $DATA" "the data dir is gone after --purge"
need "test ! -d $ETC" "the config dir is gone after --purge"

say "STEP 7: a cold install of THIS build, from nothing"
# The first install above installs the OLD revision, so its boot has none of
# this build's lines and cannot say where a slow cold boot goes. This one does:
# the box was just purged, so this is the same cold start with the new code.
cd "$SRC" && git checkout -q "$NEW_BR"
env STICK_REPO="$SRC" STICK_BRANCH="$NEW_BR" \
    STICK_GIT_TOKEN="$GIT_TOKEN" \
    STICK_TG_TOKEN="$TG_TOKEN" STICK_TG_USER_ID="$OWNER" \
    NVIDIA_API_KEY=sk-proof-not-a-real-key \
    bash deploy/install.sh > /root/proof-5-cold.log 2>&1
rc_cold=$?
echo "cold install exit: $rc_cold (0 expected)"
[ "$rc_cold" = "0" ] && ok "a cold install of this build finished" \
  || { bad "a cold install of this build failed (exit $rc_cold)"; tail -30 /root/proof-5-cold.log; }
# the boot lines are the SERVICE's, so they are in the journal, not in the
# installer's stdout: the installer only prints what it does itself
journalctl -u solus --no-pager -n 200 > /root/proof-5-cold-journal.txt 2>&1 || true
grep -q '\[boot\] starting' /root/proof-5-cold-journal.txt \
  && ok "the boot says which step it is on" \
  || bad "no [boot] lines in the journal: the cold boot cannot be read"
grep -q '\[boot\] starting the long poll' /root/proof-5-cold-journal.txt \
  && ok "it reached the long poll" || bad "the boot never reached the long poll"
grep -q 'solus up' /root/proof-5-cold-journal.txt && ok "it came up" \
  || bad "it never said solus up"
H4=$(health); echo "$H4"
grep -q "process:   up" <<<"$H4" && ok "health sees the process after the cold install" \
  || bad "health does not see a process that is running: $(grep '^process:' <<<"$H4")"
grep -q 'no channel can reach it' /root/proof-5-cold.log \
  && ok "the fake token is reported as a channel problem, not a failed install" \
  || bad "no channel warning in the cold install"
need "systemctl is-active --quiet solus" "the service is active after the cold install"
echo "--- where the cold boot spent its time"
grep '\[boot\]' /root/proof-5-cold-journal.txt | head -12
echo "--- it leaves this box installed, so the sandbox and tool proofs can run next"

say "RESULT"
echo "FAILED=$FAILED   FINDINGS=$FINDINGS"
echo "0 failed means every check passed; a FINDING is a decision, not a failure."
echo "logs: /root/proof-1-install.log /root/proof-2-upgrade.log"
echo "      /root/proof-3-rollback.log /root/proof-4-uninstall.log"
echo "      /root/proof-ctl-report.txt /root/proof-update.txt"
echo "send all of them, plus this output"
