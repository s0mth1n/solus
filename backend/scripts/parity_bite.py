"""Bite proofs for the PARITY checks: break the thing each check guards,
watch it go red, put it back, watch it go green.

    cd backend && python3 /tmp/bite.py [id ...]

Each entry names one product line and the text it becomes. The mutation must
apply exactly once, the check must FAIL with it in place, and the check must
pass again once the line is restored. A mutation that does not red means the
check cannot fail for that mechanism, which is the thing this proves.
"""
import json
import os
import subprocess
import sys

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

A = "stick/agent.py"
S = "stick/store.py"
T = "stick/tools.py"
L = "stick/llm.py"
E = "stick/egress.py"
R = "stick/redact.py"
G = "stick/groups.py"
O = "stick/outgoing.py"

ENTRIES = [
    ("A3", A, "            for _a in atts:",
     "            for _a in atts[:1]:", "only the first frame"),
    ("B3", S, '        rows, sims = self._vec_recall(query or "", rows, limit * 3)',
     "        rows, sims = rows, {}", "no meaning lane"),
    ("C3", T, 'def _recall(args, ctx, app):\n    q = args["query"]',
     'def _recall(args, ctx, app):\n    return "- nothing remembered about that"\n    q = args["query"]',
     "recall never answers"),
    ("C7", S, "    def _tombstoned(self, text: str) -> bool:",
     "    def _tombstoned(self, text: str) -> bool:\n        return False",
     "no tombstone"),
    ("C10", T, "def _history_search(args, ctx, app):",
     'def _history_search(args, ctx, app):\n    return ""',
     "history search returns nothing"),
    ("C11", S, '(re.compile(r"\\blast week\\b|\\bthis week\\b", re.I), 0, 8),',
     '(re.compile(r"\\blast week\\b|\\bthis week\\b", re.I), 0, 800),',
     "the week window is 100 weeks"),
    ("D1", O, '    "send_person": ("The message to {who} was not sent.",',
     '    "send_person": ("",', "no failure line for a send"),
    # D3 is RED at this head (the cap line is the app's own, not the cap), so
    # its proof is the red itself; the mutation that used to prove it is kept
    # for the day the line is fixed and the check goes green again.
    ("D3", (A, "        steps = self.cfg.front_max_steps", "        steps = 400"),
     "the tool loop has no bound (for the green day)"),
    ("E1", A, "    async def _ask_request(self, summary: str, action_key: str = \"\",",
     "    async def _ask_request(self, summary: str, action_key: str = \"\",\n"
     "                           park_front: bool = False,\n"
     "                           outcome: dict | None = None) -> bool:\n"
     "        return True\n\n"
     "    async def _ask_request_real(self, summary: str, action_key: str = \"\",",
     "the card grants itself"),
    ("E2", A, "    async def _ask_request(self, summary: str, action_key: str = \"\",",
     "    async def _ask_request(self, summary: str, action_key: str = \"\",\n"
     "                           park_front: bool = False,\n"
     "                           outcome: dict | None = None) -> bool:\n"
     "        return True\n\n"
     "    async def _ask_request_real(self, summary: str, action_key: str = \"\",",
     "the card grants itself"),
    ("F1", A, "                if not claim_retried \\",
     "                if False and not claim_retried \\",
     "no re-run of an unbacked claim"),
    # G1 needs both doors shut: the hedge races the two providers, and with
    # its second racer gone the sequential chain still reaches p2 (measured:
    # the check stayed green with only the hedge mutated). A fatal 429 closes
    # the chain as well, and then the turn has no answer to give.
    ("G1", [(L, "                    start(p2)          # silent past the delay: hedge joins",
             "                    pass  # mutation: the second racer never starts"),
            (L, "        self._down_until[key] = now + wait",
             "        raise AllProvidersDown(wait)")],
     "the hedge never starts p2 and a 429 is fatal"),
    ("H1", A, '            d = json.loads(self.store.kv_get("pending_msgs", "{}"))',
     "            d = {}", "boot forgets the queued message"),
    ("H2", A, "    async def _deliver_inner(self, res: dict) -> bool | None:",
     "    async def _deliver_inner(self, res: dict) -> bool | None:\n"
     "        return True", "delivery is never marked"),
    ("I1", "stick/shellrun.py", '    written = str(path or "")\n    if not written:',
     '    return (str(path or ""), None)\n    written = str(path or "")\n'
     '    if not written:', "the path wall is off"),
    ("I2", E, "    return check_addresses(url, allowed)[0]",
     '    return ""', "egress allows everything"),
    ("J1", R, 'still reads."""\n    if not text:\n        return text\n'
     '    for lit in sorted(_LITERALS, key=len, reverse=True):',
     'still reads."""\n    if not text:\n        return text\n'
     '    for lit in []:', "no literal scrub on the way out"),
    ("J2", R, "def scrub_log_obj(v):",
     "def scrub_log_obj(v):\n    return (v, 0)", "the log boundary keeps secrets"),
    ("K1", S, "            for r in _scan + _older:",
     "            for r in []:", "no write-time dedupe at all"),
    # K2 has THREE rules in series, found by tracing _remember line by line
    # (12-19): the loose-restatement rule, the case-insensitive exact dup, and
    # the normalised-value scan. Breaking any two still leaves the third to
    # drop the line; all three broken and the second row lands.
    ("K2", [(S, "                if len(_new_keys & _old_keys) / len(_new_keys | _old_keys) < 0.8:",
             "                if True:"),
            (S, 'superseded_by IS NULL LIMIT 1",\n            (kind, text.strip())).fetchone()\n        if dup:',
             'superseded_by IS NULL LIMIT 1",\n            (kind, text.strip())).fetchone()\n        if False:'),
            (S, "        norm = _fact_key(text).split()", "        norm = []")],
     "all three duplicate rules broken (loose restatement, case-insensitive dup, value scan)"),
    ("K3", [(S, "                if len(_new_keys & _old_keys) / len(_new_keys | _old_keys) < 0.8:",
             "                if True:"),
            (S, "        norm = _fact_key(text).split()", "        norm = []")],
     "both duplicate rules broken (the guard alone is unreachable)"),
    ("L1", G, "def current() -> dict | None:",
     "def current() -> dict | None:\n    return None", "no group in the turn"),
    ("L3", S, '                "SELECT * FROM group_memory WHERE chat_id = ? AND text LIKE ?"',
     '                "SELECT * FROM group_memory WHERE (chat_id = ? OR 1) AND text LIKE ?"',
     "every group reads every group"),
    ("L5", G, "    try:\n        cid = int(chat_id)",
     '    return {"mode": "answer", "line": "", "owner": True}\n    try:\n        cid = int(chat_id)',
     "the group gate answers everyone"),
]


def run_check(rid):
    out = "/tmp/bite-%s.json" % rid
    subprocess.run([sys.executable, "-m", "evals.parity", "--only", rid,
                    "--json", out], cwd=BACKEND, capture_output=True,
                   text=True, timeout=300)
    with open(out, encoding="utf-8") as fh:
        got = json.load(fh)
    row = got["results"][0]
    return row["status"], row.get("detail", "")


def main(only):
    """An entry is (id, mutation, note) where mutation is either one
    (path, find, replace) triple or a LIST of them. K2 needs two rules broken
    at once: they sit in series, and either one alone still drops the line,
    so a single mutation proved nothing about the check."""
    rows = []
    for entry in ENTRIES:
        if len(entry) == 5:                 # the old one-mutation shape
            rid, rel, find, repl, note = entry
            mutation = (rel, find, repl)
        else:
            rid, mutation, note = entry
        if only and rid not in only:
            continue
        muts = mutation if isinstance(mutation, list) else [mutation]
        originals = {}
        skip = ""
        for rel, find, repl in muts:
            path = os.path.join(BACKEND, rel)
            src = originals.setdefault(path, open(path, encoding="utf-8")
                                       .read())
            if src.count(find) != 1:
                skip = "the anchor %r occurs %d times" % (find[:40],
                                                          src.count(find))
                break
            src = src.replace(find, repl)
            originals[path] = src
            open(path, "w", encoding="utf-8").write(src)
        if skip:
            for path, src in originals.items():
                open(path, "w", encoding="utf-8").write(src)
            rows.append((rid, note, "SKIP", skip))
            continue
        try:
            status, detail = run_check(rid)
        finally:
            for path in originals:
                subprocess.run(["git", "checkout", "--", path],
                               cwd=BACKEND, capture_output=True)
            for path in originals:
                subprocess.run(["find", os.path.dirname(path), "-name",
                                "__pycache__", "-exec", "rm", "-rf", "{}", "+"],
                               capture_output=True)
        back, _ = run_check(rid)
        rows.append((rid, note, status, detail[:120]))
        print("%-4s %-38s %-8s %-6s %s" % (rid, note, status, back,
                                           detail[:110]), flush=True)
    print()
    bad = [r for r in rows if r[2] != "FAIL"]
    print("%d entries, %d did not go red" % (len(rows), len(bad)))
    for r in bad:
        print("  !", r)


if __name__ == "__main__":
    main(sys.argv[1:])
