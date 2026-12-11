#!/bin/sh
# Publish the agent.py mirror for one commit to the orphan branch mirror/agent.
#
# Atomic by construction: this regenerates the mirror from the commit given,
# commits it on mirror/agent, pushes that branch, and then re-reads the remote
# to confirm the branch head is the commit it just made AND that the manifest
# on it names the code commit. Any failure exits non-zero, so a caller that
# pushes the trunk head afterwards can refuse to.
#
#   scripts/publish_mirror.sh <code-commit> [push-url]
#
# push-url defaults to $SOLUS_PUSH_URL. The URL may carry a token; it is never
# printed.
set -e
cd "$(dirname "$0")/.."
COMMIT=${1:?usage: publish_mirror.sh <code-commit> [push-url]}
URL=${2:-$SOLUS_PUSH_URL}
[ -n "$URL" ] || { echo "publish_mirror: no push url (set SOLUS_PUSH_URL)" >&2; exit 2; }
FULL=$(git rev-parse "$COMMIT^{commit}")
WT=${MIRROR_WT:-/tmp/solus-mirror-wt}

# 1. the source as that commit holds it, never the working tree
rm -rf "$WT.src" && mkdir -p "$WT.src"
git show "$FULL:backend/solus/agent.py" > "$WT.src/agent.py"

# 2. the mirror files, built from that byte stream
python3 - "$WT.src/agent.py" "$FULL" "$WT.src" <<'PY'
import hashlib, json, os, sys, time
src, commit, out = sys.argv[1], sys.argv[2], sys.argv[3]
data = open(src, "rb").read()
CH = 900_000
os.makedirs(os.path.join(out, "mirror"), exist_ok=True)
parts = []
for i in range(0, len(data), CH):
    b = data[i:i + CH]
    n = "agent.py.part-%03d" % (i // CH)
    open(os.path.join(out, "mirror", n), "wb").write(b)
    parts.append({"name": n, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()})
man = {"path": "backend/solus/agent.py", "size_bytes": len(data),
       "sha256": hashlib.sha256(data).hexdigest(), "chunk_size": CH,
       "chunk_count": len(parts), "chunks": parts, "commit": commit,
       "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
       "reassemble": "cat mirror/agent.py.part-* in name order, then check sha256"}
open(os.path.join(out, "mirror", "agent.py.manifest.json"), "w").write(
    json.dumps(man, indent=2) + "\n")
print("mirror: %d bytes, %d parts, %s" % (len(data), len(parts), man["sha256"]))
PY

# 3. the orphan worktree, updated to that content only
if [ ! -e "$WT/.git" ]; then
    git worktree add -q --detach "$WT" mirror/agent 2>/dev/null \
        || git worktree add -q --detach -b mirror/agent "$WT"
fi
# the mirror commit is a child of whatever the branch already holds, so a
# publish is a fast-forward and never needs a force: the orphan is created
# once, and every later publish rewrites its contents on top of it
git -C "$WT" fetch -q "$URL" "refs/heads/mirror/agent:refs/remotes/origin/mirror/agent" 2>/dev/null || true
if git -C "$WT" rev-parse -q --verify refs/remotes/origin/mirror/agent >/dev/null; then
    git -C "$WT" checkout -q -B mirror/agent refs/remotes/origin/mirror/agent
elif git -C "$WT" rev-parse -q --verify refs/heads/mirror/agent >/dev/null; then
    git -C "$WT" checkout -q mirror/agent
else
    git -C "$WT" checkout -q --orphan mirror/agent
fi
git -C "$WT" rm -rqf . 2>/dev/null || true
mkdir -p "$WT/mirror"
cp "$WT.src"/mirror/agent.py.manifest.json "$WT.src"/mirror/agent.py.part-* "$WT/mirror/"
# every tracked path at that commit: a reader cannot enumerate a directory
# (the listing truncates), so the set is stated rather than discovered
git ls-tree -r --name-only "$FULL" > "$WT/mirror/paths.txt"
cat > "$WT/README.md" <<'EOF'
Generated mirror of backend/solus/agent.py for readers the GitHub contents API
cannot serve (empty body above 1 MB). Do not edit by hand:
scripts/mirror_agent.py regenerates it and scripts/publish_mirror.sh publishes it.
Reassemble: cat mirror/agent.py.part-* in name order, then compare sha256 with
the manifest.
EOF
git -C "$WT" add -A
git -C "$WT" -c user.name="Instinct Agent" -c user.email="agent@instinct.com" \
    commit -q -m "mirror: agent.py at $(git rev-parse --short "$FULL")" || true
NEW=$(git -C "$WT" rev-parse HEAD)

# 4. push, then prove the remote holds what this run built
git -C "$WT" push "$URL" "$NEW:refs/heads/mirror/agent" 2>&1 | sed "s#$URL#***#g"
REMOTE=$(git -C "$WT" ls-remote "$URL" refs/heads/mirror/agent 2>/dev/null | cut -f1)
[ "$REMOTE" = "$NEW" ] || { echo "publish_mirror: remote head $REMOTE != $NEW" >&2; exit 3; }
GOT=$(git -C "$WT" show "$NEW:mirror/agent.py.manifest.json" | python3 -c \
    'import json,sys; print(json.load(sys.stdin)["commit"])')
[ "$GOT" = "$FULL" ] || { echo "publish_mirror: manifest names $GOT, not $FULL" >&2; exit 4; }
echo "mirror/agent published: $NEW names $FULL"

# 5. the pointer on the code branch: a few hundred bytes, and the reader
# needs no branch ref - it reads this file at the code sha, then fetches
# the manifest and chunks at the mirror sha named here
python3 - "$NEW" "$FULL" "$WT/mirror/agent.py.manifest.json" <<'PY2'
import json, sys, time
mirror_sha, code_commit, man_path = sys.argv[1], sys.argv[2], sys.argv[3]
man = json.load(open(man_path))
ptr = {"mirror_branch": "mirror/agent", "mirror_head": mirror_sha,
       "manifest_path": "mirror/agent.py.manifest.json",
       "code_path": man["path"], "code_commit": code_commit,
       "size_bytes": man["size_bytes"], "sha256": man["sha256"],
       "chunk_size": man["chunk_size"], "chunk_count": man["chunk_count"],
       "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
       "read": "fetch mirror/agent.py.manifest.json and the parts at "
               "mirror_head, reassemble in name order, compare sha256"}
open("mirror/POINTER.json", "w").write(json.dumps(ptr, indent=2) + "\n")
PY2
git add mirror/POINTER.json
if git diff --cached --quiet; then
    echo "publish_mirror: pointer already current"
else
    git -c user.name="Instinct Agent" -c user.email="agent@instinct.com" \
        commit -q -m "mirror: pointer to mirror/agent $(echo "$NEW" | cut -c1-7) for $(echo "$FULL" | cut -c1-7)"
fi
POINTER=$(git rev-parse HEAD)
GOT=$(python3 -c 'import json;print(json.load(open("mirror/POINTER.json"))["mirror_head"])')
[ "$GOT" = "$NEW" ] || { echo "publish_mirror: pointer names $GOT, mirror head is $NEW" >&2; exit 7; }
# 6. THE TREE IS WHAT WAS GATED, BY CONSTRUCTION. Steps 4 and 5 prove the
# mirror names this commit; nothing proved the tree the caller pushes to
# main carries the gated source and nothing else. The caller assembles that
# commit from THIS tree, so the assertion belongs here - otherwise "main's
# tree is what was gated" is true only because whoever assembled it was
# careful (verifier, 12-11).
if [ "$POINTER" = "$FULL" ]; then
    echo "tree check: pointer already current at $FULL, nothing to compare"
else
    CHANGED=$(git diff --name-only "$FULL" "$POINTER" | sort | tr '\n' ' ')
    if [ "$CHANGED" != "mirror/POINTER.json " ]; then
        echo "publish_mirror: the pointer commit changes '$CHANGED', not" \
             "mirror/POINTER.json alone - refusing to publish a tree that" \
             "is not the gated source plus the pointer" >&2
        exit 8
    fi
    echo "tree check: $FULL -> $POINTER changes mirror/POINTER.json only"
fi
echo "POINTER_COMMIT=$POINTER"
