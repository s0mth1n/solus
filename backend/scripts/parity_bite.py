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

A = "solus/agent.py"
S = "solus/store.py"
T = "solus/tools.py"
L = "solus/llm.py"
E = "solus/egress.py"
R = "solus/redact.py"
G = "solus/groups.py"
O = "solus/outgoing.py"
RES = "solus/research.py"

ENTRIES = [
    ("A3", A, "            for _a in atts:",
     "            for _a in atts[:1]:", "only the first frame"),
    ("B3", S, '        rows, sims = self._vec_recall(query or "", rows, limit * 3)',
     "        rows, sims = rows, {}", "no meaning lane"),
    ("C3",
     ('solus/tools.py',
      'def _recall(args, ctx, app):\n    from .store import StoreUnreadable\n',
      'def _recall(args, ctx, app):\n'
      '    return "- nothing remembered about that"\n'
      '    from .store import StoreUnreadable\n'),
     'recall never answers (anchor refreshed: the body is _recall_reads)'),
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
    ("I1", "solus/shellrun.py", '    written = str(path or "")\n    if not written:',
     '    return (str(path or ""), None)\n    written = str(path or "")\n'
     '    if not written:', "the path wall is off"),
    ("I2", E, "    return check_addresses(url, allowed)[0]",
     '    return ""', "egress allows everything"),
    ("J1",
     [('solus/redact.py',
       '    for lit in sorted(_LITERALS, key=len, reverse=True):\n'
       '        if lit in text:\n'
       '            text = text.replace(lit, "[redacted]")\n'
       '    text = _redact_pem(text)\n'
       '    text, held = hold_placeholders(text)\n',
       '    for lit in []:\n'
       '        if lit in text:\n'
       '            text = text.replace(lit, "[redacted]")\n'
       '    text = _redact_pem(text)\n'
       '    text, held = hold_placeholders(text)\n'),
      ('solus/redact.py',
       '    text, _held = hold_placeholders(text)\n'
       '    for lit in sorted(_LITERALS, key=len, reverse=True):\n'
       '        if lit in text:\n'
       '            text = text.replace(lit, "[redacted]")\n'
       '    text = _redact_pem(text)\n'
       '    from . import secrets\n'
       '    text = secrets.scrub(text)\n'
       '    def _sub(m: re.Match) -> str:',
       '    text, _held = hold_placeholders(text)\n'
       '    for lit in []:\n'
       '        if lit in text:\n'
       '            text = text.replace(lit, "[redacted]")\n'
       '    text = _redact_pem(text)\n'
       '    from . import secrets\n'
       '    text = secrets.scrub(text)\n'
       '    def _sub(m: re.Match) -> str:'),
      ('solus/redact.py',
       '    if not text:\n'
       '        return text\n'
       '    text, _held = hold_placeholders(text)\n'
       '    for lit in sorted(_LITERALS, key=len, reverse=True):\n'
       '        if lit in text:\n'
       '            text = text.replace(lit, "[redacted]")\n'
       '    text = _redact_pem(text)\n'
       '    from . import secrets\n'
       '    text = secrets.scrub(text)\n'
       '    text = _scrub_credential_classes(text)\n'
       '    text = _SSN_RE.sub("[redacted]", text)\n'
       '    text = _scrub_cards(text)',
       '    if not text:\n'
       '        return text\n'
       '    text, _held = hold_placeholders(text)\n'
       '    for lit in []:\n'
       '        if lit in text:\n'
       '            text = text.replace(lit, "[redacted]")\n'
       '    text = _redact_pem(text)\n'
       '    from . import secrets\n'
       '    text = secrets.scrub(text)\n'
       '    text = _scrub_credential_classes(text)\n'
       '    text = _SSN_RE.sub("[redacted]", text)\n'
       '    text = _scrub_cards(text)'),
      ('solus/redact.py',
       '    text, held = hold_placeholders(text)\n'
       '    for lit in sorted(_LITERALS, key=len, reverse=True):\n'
       '        if lit in text:\n'
       '            text = text.replace(lit, "[redacted]")\n'
       '    text = _redact_pem(text)\n'
       '    from . import secrets\n'
       '    text = secrets.scrub(text)\n'
       '    # (the key shapes run inside',
       '    text, held = hold_placeholders(text)\n'
       '    for lit in []:\n'
       '        if lit in text:\n'
       '            text = text.replace(lit, "[redacted]")\n'
       '    text = _redact_pem(text)\n'
       '    from . import secrets\n'
       '    text = secrets.scrub(text)\n'
       '    # (the key shapes run inside'),
      ('solus/redact.py',
       '    text = _sub_shapes(text, _CHAT_SHAPES)[0]\n'
       '    return release_placeholders(text, held)\n',
       '    return release_placeholders(text, held)\n')],
     'no scrub on the way out: the literal loop in all four sinks and the '
     '_CHAT_SHAPES gate (the union of the doors is pinned, no single door is)'),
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
    # ---- the nine that had no mutation before 12-21 (measured at 5a32f024)
    ("A1",
     ('solus/agent.py',
      '    total = sum(len(i.get("text") or "") for i in items)\n'
      '    wait = getattr(cfg, "burst_debounce", 5.0)',
      '    return 0.0      # mutation: no merge window at all\n'
      '    total = sum(len(i.get("text") or "") for i in items)\n'
      '    wait = getattr(cfg, "burst_debounce", 5.0)'),
     'the burst window is zero, so every fragment is its own turn'),
    ("A4",
     ('solus/agent.py',
      '            extracted, _read_meta = await asyncio.to_thread(\n'
      '                docread.read_document, path)',
      '            extracted, _read_meta = "", {}   # mutation: never read'),
     'the file is never read'),
    ("A5",
     ('solus/agent.py',
      '        mid = await self._say(line, reply_to=origin)',
      '        mid = None      # mutation: the start line never goes out'),
     "the start line is never sent (the check reds on 'one line only, so "
     "nothing said it started', not on an AttributeError from a later use of "
     'mid)'),
    ("C1",
     ('solus/agent.py',
      '    if not items:\n'
      '        return False\n'
      '    last = (items[-1].get("text") or "").strip()',
      '    return False    # mutation: the chain never holds\n'
      '    if not items:\n'
      '        return False\n'
      '    last = (items[-1].get("text") or "").strip()'),
     'the chain never holds'),
    ("C5",
     ('solus/agent.py',
      '                status="tentative" if _hedged else "confirmed")',
      '                status="confirmed")   # mutation: no hedge'),
     'a maybe is stored as confirmed'),
    ("C6",
     ('solus/agent.py',
      '        if tools.looks_secret(q):\n'
      '            # A CARD NUMBER IN A DAY STATEMENT WAS STORED WITH',
      '        if False:\n'
      '            # A CARD NUMBER IN A DAY STATEMENT WAS STORED WITH'),
     'the day-fact writer stores a card number'),
    ("C6-extract",
     ('solus/agent.py',
      '        if tools.looks_secret(fact):\n'
      '            # refusal is scoped to the secret-shaped sentence',
      '        if False:\n'
      '            # refusal is scoped to the secret-shaped sentence'),
     'the extractor stores a card number the model handed it'),
    ("C9",
     ('solus/agent.py',
      '    delta = (_WD_NUM[word] - today.weekday()) % 7',
      '    delta = ((_WD_NUM[word] - today.weekday()) % 7) + 1   # mutation: '
      'the date is off by a day'),
     'the computed date is a day off, so the weekday is wrong'),
    ("F3",
     ('solus/research.py',
      '                "single": len(sids) == 1,',
      '                "single": False,   # mutation: no single-source flag'),
     'a single-source figure is not flagged'),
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
