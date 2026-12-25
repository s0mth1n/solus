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
# push-url defaults to $STICK_PUSH_URL. The URL may carry a token; it is never
# printed.
set -e
cd "$(dirname "$0")/.."
COMMIT=${1:?usage: publish_mirror.sh <code-commit> [push-url]}
URL=${2:-$STICK_PUSH_URL}
[ -n "$URL" ] || { echo "publish_mirror: no push url (set STICK_PUSH_URL)" >&2; exit 2; }
FULL=$(git rev-parse "$COMMIT^{commit}")
# the trunk commit this publish will hang the pointer on, read BEFORE anything
# is pushed: an unreadable trunk is a refusal, not a guess (builder 12-11)
REMOTE_MAIN=$(git ls-remote "$URL" refs/heads/main 2>/dev/null | cut -f1)
[ -n "$REMOTE_MAIN" ] || {
    echo "publish_mirror: cannot read refs/heads/main at the push url, so the" \
         "commit to push cannot be built - refusing before anything is pushed" >&2
    exit 9
}
WT=${MIRROR_WT:-/tmp/stick-mirror-wt}

# 1. the source as that commit holds it, never the working tree
rm -rf "$WT.src" && mkdir -p "$WT.src"
git show "$FULL:backend/stick/agent.py" > "$WT.src/agent.py"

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
man = {"path": "backend/stick/agent.py", "size_bytes": len(data),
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
        || git worktree add -q -b mirror/agent "$WT"   # -b and --detach are\
                                                       # mutually exclusive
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
Generated mirror of backend/stick/agent.py for readers the GitHub contents API
cannot serve (empty body above 1 MB). Do not edit by hand:
scripts/mirror_agent.py regenerates it and scripts/publish_mirror.sh publishes it.
Reassemble: cat mirror/agent.py.part-* in name order, then compare sha256 with
the manifest.
EOF
git -C "$WT" add -A
git -C "$WT" -c user.name="Instinct Agent" -c user.email="agent@instinct.com" \
    commit -q -m "mirror: agent.py at $(git rev-parse --short "$FULL")" || true
NEW=$(git -C "$WT" rev-parse HEAD)

# 3b. THE POINTER IS BUILT ON THE CODE COMMIT, NOT ON THE CALLER'S HEAD.
# It used to be committed in whatever checkout called this script, so a
# caller whose branch had moved on got a pointer commit carrying its later
# commits, and the tree check refused AFTER the mirror had been pushed -
# a half-publish from the outside (builder 12-11). Now the pointer is a
# child of $FULL by construction and the check runs before anything is
# pushed.
WT_PTR=$WT.ptr
# a removed directory can still be REGISTERED, and `worktree add` then fails
# with "missing but already registered" - which is what happened on the second
# real publish (12-11). Unregister, then remove, then prune: any one of them
# alone leaves the next run unable to start.
git worktree remove --force "$WT_PTR" 2>/dev/null || true
rm -rf "$WT_PTR"
git worktree prune
git worktree add -q --detach "$WT_PTR" "$FULL"
mkdir -p "$WT_PTR/mirror"
python3 - "$NEW" "$FULL" "$WT/mirror/agent.py.manifest.json" "$WT_PTR/mirror/POINTER.json" <<'PYPTR'
import json, sys, time
mirror_sha, code_commit, man_path, out = sys.argv[1:5]
man = json.load(open(man_path))
ptr = {"mirror_branch": "mirror/agent", "mirror_head": mirror_sha,
       "manifest_path": "mirror/agent.py.manifest.json",
       "code_path": man["path"], "code_commit": code_commit,
       "size_bytes": man["size_bytes"], "sha256": man["sha256"],
       "chunk_size": man["chunk_size"], "chunk_count": man["chunk_count"],
       "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
       "read": "fetch mirror/agent.py.manifest.json and the parts at "
               "mirror_head, reassemble in name order, compare sha256"}
open(out, "w").write(json.dumps(ptr, indent=2) + "\n")
PYPTR
git -C "$WT_PTR" add mirror/POINTER.json
if git -C "$WT_PTR" diff --cached --quiet; then
    # $FULL already carries this exact pointer: nothing to publish
    POINTER=$FULL
else
    git -C "$WT_PTR" -c user.name="Instinct Agent" \
        -c user.email="agent@instinct.com" commit -q \
        -m "mirror: pointer to mirror/agent $(echo "$NEW" | cut -c1-7) for $(echo "$FULL" | cut -c1-7)"
    POINTER=$(git -C "$WT_PTR" rev-parse HEAD)
fi
CHANGED=$(git -C "$WT_PTR" diff --name-only "$FULL" "$POINTER" | sort | tr '\n' ' ')
if [ "$CHANGED" != "mirror/POINTER.json " ] && [ "$POINTER" != "$FULL" ]; then
    echo "publish_mirror: the pointer commit changes '$CHANGED', not" \
         "mirror/POINTER.json alone - refusing to publish, and nothing has" \
         "been pushed" >&2
    exit 8
fi

# 4. push, then prove the remote holds what this run built
git -C "$WT" push "$URL" "$NEW:refs/heads/mirror/agent" 2>&1 | sed "s#$URL#***#g"
REMOTE=$(git -C "$WT" ls-remote "$URL" refs/heads/mirror/agent 2>/dev/null | cut -f1)
[ "$REMOTE" = "$NEW" ] || { echo "publish_mirror: remote head $REMOTE != $NEW" >&2; exit 3; }
GOT=$(git -C "$WT" show "$NEW:mirror/agent.py.manifest.json" | python3 -c \
    'import json,sys; print(json.load(sys.stdin)["commit"])')
[ "$GOT" = "$FULL" ] || { echo "publish_mirror: manifest names $GOT, not $FULL" >&2; exit 4; }
echo "mirror/agent published: $NEW names $FULL"

# 6. THE COMMIT TO PUSH TO MAIN, BUILT AND CHECKED HERE. The script can no
# longer half-publish, but the assembly around it still could: on 12-11 main
# briefly carried the gated source with NO mirror/POINTER.json, because the
# caller built main's commit from the code commit's tree. Anyone reading main
# through the mirror would have found no pointer. So the commit is built here,
# its tree is the POINTER commit's tree by construction, and it is verified
# against $FULL before it is printed. Nothing about this is left to a caller's
# memory of the recipe.
MAIN_TREE=$(git -C "$WT_PTR" rev-parse "$POINTER^{tree}")
MAIN=$(git -C "$WT_PTR" -c user.name="Instinct Agent" \
    -c user.email="agent@instinct.com" commit-tree "$MAIN_TREE" \
    -p "$REMOTE_MAIN" \
    -m "mirror: pointer to mirror/agent $(echo "$NEW" | cut -c1-7) for $(echo "$FULL" | cut -c1-7)")
[ "$(git -C "$WT_PTR" rev-parse "$MAIN^{tree}")" = "$MAIN_TREE" ] || {
    echo "publish_mirror: main's tree is not the pointer commit's tree" >&2
    exit 10
}
CHANGED_MAIN=$(git -C "$WT_PTR" diff --name-only "$FULL" "$MAIN" | sort | tr '\n' ' ')
[ "$CHANGED_MAIN" = "mirror/POINTER.json " ] || {
    echo "publish_mirror: the commit for main changes '$CHANGED_MAIN', not" \
         "mirror/POINTER.json alone - refusing to name a tree that is not" \
         "the gated source plus the pointer" >&2
    exit 10
}
[ "$(git -C "$WT_PTR" rev-parse "$MAIN:backend/stick/agent.py")" = \
  "$(git -C "$WT_PTR" rev-parse "$FULL:backend/stick/agent.py")" ] || {
    echo "publish_mirror: main's agent.py is not the gated commit's" >&2
    exit 10
}
echo "main commit: $MAIN on $REMOTE_MAIN, tree is the pointer commit's," \
     "agent.py matches $(echo "$FULL" | cut -c1-7)"
echo "MAIN_COMMIT=$MAIN"
echo "MAIN_PARENT=$REMOTE_MAIN"
echo "POINTER_COMMIT=$POINTER"
