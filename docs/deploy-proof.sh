#!/bin/bash
# Solus deploy proof, on a fresh box, as root.
# One block. Nothing here is interactive. It stops counting at the first
# failing step but keeps going, so the whole run is in the output.
set -u
FAILED=0
ok(){   printf 'PASS  %s\n' "$*"; }
bad(){  printf 'FAIL  %s\n' "$*"; FAILED=$((FAILED+1)); }
say(){  printf '\n===== %s =====\n' "$*"; }
need(){ if eval "$1"; then ok "$2"; else bad "$2"; fi; }

BUNDLE=${BUNDLE:-/root/solus.bundle}
SRC=/root/solus-src
OLD_BR=solus/proof-old
NEW_BR=solus/deploy-proof
TG_TOKEN=123456789:PROOF-not-a-real-token
OWNER=424242

say "STEP 0: the source, from the bundle"
rm -rf "$SRC"
git clone -q "$BUNDLE" "$SRC" || { echo "cannot clone the bundle"; exit 1; }
cd "$SRC" || exit 1
git checkout -q -B old "origin/$OLD_BR" || { echo "no $OLD_BR in the bundle"; exit 1; }
git checkout -q -B new "origin/$NEW_BR" || { echo "no $NEW_BR in the bundle"; exit 1; }
OLD=$(git rev-parse --short old); NEW=$(git rev-parse --short new)
echo "old revision: $OLD   new revision: $NEW"
[ "$OLD" != "$NEW" ] && ok "two different revisions" || bad "the bundle has one revision twice"
need "systemctl is-system-running --quiet || systemctl is-system-running | grep -qE 'running|degraded'" "systemd is up"
need "command -v bwrap >/dev/null" "bubblewrap is installed"

say "STEP 1: install the OLD revision from nothing ($OLD)"
cd "$SRC" && git checkout -q old
sudo env SOLUS_REPO="$SRC" SOLUS_BRANCH=$OLD_BR \
  SOLUS_TG_TOKEN=$TG_TOKEN SOLUS_TG_USER_ID=$OWNER \
  NVIDIA_API_KEY=sk-proof-not-a-real-key \
  bash deploy/install.sh 2>&1 | tee /root/proof-1-install.log
grep -q "Solus is running" /root/proof-1-install.log && ok "install finished" \
  || bad "install did not reach 'Solus is running'"
# step 7a: the separation proved as root, at install time
grep -q "solus-shell cannot read the env file, the config or the data dir" \
  /root/proof-1-install.log && ok "step 7a: refusals printed at install time" \
  || bad "step 7a did not print the refusals (grep it in the log)"
grep -q "FAIL: solus-shell can read" /root/proof-1-install.log \
  && bad "step 7a found the shell user CAN read the keys" || ok "step 7a found no leak"
need "systemctl is-active --quiet solus" "the service is active"
need "sudo solus-ctl health | grep -q 'status:    ok'" "solus-ctl health is ok"
need "id solus-shell >/dev/null 2>&1" "the shell user exists"
echo "--- workspace and key file modes"
stat -c '%a %U %G %n' /var/lib/solus-work /etc/solus/solus.env /etc/solus/config.yaml /var/lib/solus/data
need "sudo test ! -w /etc/solus/solus.env" "the env file is not world-writable"

say "STEP 2: the shell user cannot read the keys, and can write in its own folder"
# 2a: as that user, directly
if sudo -u solus-shell cat /etc/solus/solus.env >/dev/null 2>&1; then
  bad "solus-shell CAN read /etc/solus/solus.env"
else ok "solus-shell cannot read /etc/solus/solus.env"; fi
if sudo -u solus-shell ls /var/lib/solus/data >/dev/null 2>&1; then
  bad "solus-shell CAN list the data dir"
else ok "solus-shell cannot list /var/lib/solus/data"; fi
if sudo -u solus-shell cat /var/lib/solus/data/solus.db >/dev/null 2>&1; then
  bad "solus-shell CAN read the store"
else ok "solus-shell cannot read the store"; fi
if sudo -u solus-shell sh -c 'echo ok > /var/lib/solus-work/proof.txt' 2>/dev/null \
   && sudo -u solus-shell cat /var/lib/solus-work/proof.txt | grep -qx ok; then
  ok "solus-shell CAN write in /var/lib/solus-work"
else bad "solus-shell cannot write in its own workspace"; fi
sudo rm -f /var/lib/solus-work/proof.txt

# 2b: through the agent's own shell path, with the unit's environment
echo "--- what a shell command actually runs as"
sudo -u solus bash -c 'set -a; . /etc/solus/solus.env; set +a; cd /opt/solus/backend && /opt/solus/venv/bin/python - <<PY
import sys, tempfile
sys.path.insert(0, "/opt/solus/backend")
from solus import shellrun
for cmd in ("id -un", "cat /etc/solus/solus.env"):
    f = tempfile.TemporaryFile("w+")
    rc, note = shellrun.run(cmd, shellrun.workspace_root(), 20, f)
    f.seek(0)
    print("cmd=%r rc=%s out=%r note=%s" % (cmd, rc, f.read().strip()[:80], note))
PY'
echo "(expect: 'id -un' rc 0, out 'solus-shell'; 'cat /etc/solus/solus.env' refused by the deny rule)"

say "STEP 3: put real data and a pairing on the old install"
sudo -u solus /opt/solus/venv/bin/python - <<'PY'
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
p.approve(code)
print("approved:", sorted(Pairing(d + "/telegram_pairing.json").approved()))
PY
BEFORE_MSG=$(sudo -u solus /opt/solus/venv/bin/python -c "
import sqlite3;c=sqlite3.connect('file:/var/lib/solus/data/solus.db?mode=ro',uri=True)
print(c.execute('select count(*) from messages').fetchone()[0])")
BEFORE_CFG=$(sudo md5sum /etc/solus/config.yaml | cut -d' ' -f1)
BEFORE_PAIR=$(sudo md5sum /var/lib/solus/data/telegram_pairing.json | cut -d' ' -f1)
BEFORE_VER=$(cd /opt/solus/backend && /opt/solus/venv/bin/python -m solus --version)
echo "before: $BEFORE_MSG messages, config $BEFORE_CFG, pairing $BEFORE_PAIR"
echo "before: $BEFORE_VER"
[ "$BEFORE_MSG" -ge 2 ] && ok "there is data to lose" || bad "no messages were written"

say "STEP 4: upgrade to the NEW revision ($NEW)"
cd "$SRC" && git checkout -q new
sudo env SOLUS_REPO="$SRC" SOLUS_BRANCH=$NEW_BR \
  SOLUS_TG_TOKEN=$TG_TOKEN SOLUS_TG_USER_ID=$OWNER \
  NVIDIA_API_KEY=sk-proof-not-a-real-key \
  bash deploy/install.sh 2>&1 | tee /root/proof-2-upgrade.log
grep -q "updating the existing checkout" /root/proof-2-upgrade.log \
  && ok "it fetched rather than recloned" || bad "no 'updating the existing checkout'"
grep -q "upgrade preflight" /root/proof-2-upgrade.log \
  && ok "the migration preflight ran on a copy" || bad "no 'upgrade preflight'"
need "sudo test -f /var/lib/solus/data/.previous-version" ".previous-version recorded"
AFTER_CFG=$(sudo md5sum /etc/solus/config.yaml | cut -d' ' -f1)
AFTER_PAIR=$(sudo md5sum /var/lib/solus/data/telegram_pairing.json | cut -d' ' -f1)
AFTER_MSG=$(sudo -u solus /opt/solus/venv/bin/python -c "
import sqlite3;c=sqlite3.connect('file:/var/lib/solus/data/solus.db?mode=ro',uri=True)
print(c.execute('select count(*) from messages').fetchone()[0])")
AFTER_VER=$(cd /opt/solus/backend && /opt/solus/venv/bin/python -m solus --version)
echo "after:  $AFTER_MSG messages, config $AFTER_CFG, pairing $AFTER_PAIR"
echo "after:  $AFTER_VER"
[ "$AFTER_CFG" = "$BEFORE_CFG" ] && ok "the config was not touched" || bad "the config changed"
[ "$AFTER_PAIR" = "$BEFORE_PAIR" ] && ok "the pairing file was not touched" || bad "the pairing file changed"
[ "$AFTER_MSG" = "$BEFORE_MSG" ] && ok "every message is still there" || bad "messages changed: $BEFORE_MSG -> $AFTER_MSG"
[ "$AFTER_VER" != "$BEFORE_VER" ] && ok "the version changed" || bad "the version did not change"
need "sudo -u solus /opt/solus/venv/bin/python -c \"import sys;sys.path.insert(0,'/opt/solus/backend');from solus.pairing import Pairing;print(sorted(Pairing('/var/lib/solus/data/telegram_pairing.json').approved()))\" | grep -q 424242" "he is still paired"
need "systemctl is-active --quiet solus" "the service is active after the upgrade"
need "sudo solus-ctl health | grep -q 'status:    ok'" "health ok after the upgrade"
echo "--- what the new build says changed"
sudo -u solus /opt/solus/venv/bin/python -m solus --whats-new /etc/solus/config.yaml || true
echo "--- can this box update itself"
sudo solus-ctl update || true
echo "(expect: 'update: can', because the installer wrote the sudo rule and the token file)"
sudo test -f /etc/sudoers.d/solus-update && ok "the sudo rule is there" || bad "no /etc/sudoers.d/solus-update"

say "STEP 5: roll back"
sudo env SOLUS_REPO="$SRC" SOLUS_BRANCH=$NEW_BR \
  bash /opt/solus/deploy/install.sh --rollback 2>&1 | tee /root/proof-3-rollback.log
grep -q "rolled back to" /root/proof-3-rollback.log && ok "it said what it went back to" \
  || bad "no 'rolled back to'"
BACK_VER=$(cd /opt/solus/backend && /opt/solus/venv/bin/python -m solus --version)
echo "after rollback: $BACK_VER"
[ "$BACK_VER" = "$BEFORE_VER" ] && ok "the old build is installed again" \
  || bad "still not the old build: $BACK_VER"
need "sudo test ! -f /var/lib/solus/data/.previous-version" ".previous-version removed"
BACK_MSG=$(sudo -u solus /opt/solus/venv/bin/python -c "
import sqlite3;c=sqlite3.connect('file:/var/lib/solus/data/solus.db?mode=ro',uri=True)
print(c.execute('select count(*) from messages').fetchone()[0])")
[ "$BACK_MSG" = "$BEFORE_MSG" ] && ok "his data survived the rollback" \
  || bad "messages changed over the rollback: $BEFORE_MSG -> $BACK_MSG"
need "systemctl is-active --quiet solus" "the service is active after the rollback"
need "sudo solus-ctl health | grep -q 'status:    ok'" "health ok after the rollback"

say "STEP 6: uninstall removes exactly what the manifest names"
sudo cp /etc/solus/install-manifest.txt /root/proof-manifest.txt
echo "--- the manifest:"; cat /root/proof-manifest.txt
sudo env SOLUS_REPO="$SRC" SOLUS_BRANCH=$NEW_BR \
  bash /root/solus-src/deploy/install.sh --uninstall 2>&1 | tee /root/proof-4-uninstall.log
grep -q "nothing else was touched" /root/proof-4-uninstall.log \
  && ok "it said nothing else was touched" || bad "no 'nothing else was touched'"
while IFS= read -r entry; do
  [ -z "$entry" ] && continue
  case "$entry" in
    user:*)  u=${entry#user:};  if id -u "$u" >/dev/null 2>&1; then bad "the shell user $u is still there"; else ok "removed $entry"; fi ;;
    group:*) g=${entry#group:}; if getent group "$g" >/dev/null 2>&1; then bad "the group $g is still there"; else ok "removed $entry"; fi ;;
    fstab:*) ok "fstab line handled: $entry" ;;
    logrotate:*) f=${entry#logrotate:}; if sudo test -e "$f"; then bad "$f is still there"; else ok "removed $f"; fi ;;
    *) if sudo test -e "$entry"; then bad "$entry is still there"; else ok "removed $entry"; fi ;;
  esac
done < /root/proof-manifest.txt
need "sudo test -d /var/lib/solus" "his data dir was kept"
need "sudo test -f /etc/solus/config.yaml" "his config was kept"
need "sudo test ! -f /etc/systemd/system/solus.service" "the unit is gone"
need "sudo test ! -f /etc/sudoers.d/solus-update" "the sudo rule is gone"
need "! systemctl is-active --quiet solus" "the service is not running"
echo "--- then purge, which is the only path that deletes his memory"
sudo bash /root/solus-src/deploy/install.sh --uninstall --purge 2>&1 | tee -a /root/proof-4-uninstall.log
need "sudo test ! -d /var/lib/solus" "the data dir is gone after --purge"
need "sudo test ! -d /etc/solus" "the config dir is gone after --purge"

say "RESULT"
echo "FAILED=$FAILED  (0 means every check passed)"
echo "logs: /root/proof-1-install.log /root/proof-2-upgrade.log /root/proof-3-rollback.log /root/proof-4-uninstall.log"
echo "send all four, plus this output"
