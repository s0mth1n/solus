"""Watch the semantic recall lane run, and watch the midpoint do its job.

Run from anywhere: `python3 tools/vec_probe.py`. For each case it builds
a throwaway store, writes facts that differ only in text, and asks one
question whose answer shares no word with it. Then it ranks twice - once
with a no-bm25 row scored as the worst magnitude (what the code did
before 12-13) and once at the midpoint (what it does now) - and prints
what each does with the correct answer.

Two cases, on purpose:

  COMFORTABLE MARGIN - the headline. A paraphrase that is plainly the
  same thing, well clear of the 0.40 cosine floor, so the observation
  does not rest on a rounding of the threshold.

  MARGINAL - kept because it is informative about where the floor sits:
  a real paraphrase at 0.422, two hundredths above the cutoff. Same
  ranking shape, no room to spare. It is labelled as marginal in its own
  output so nobody mistakes it for the headline.

A third case is a LIMIT, not a headline: TWO SEMANTIC ROWS. Every row
that arrives with no bm25 is given the same relevance, 0.5, so the
constant can place a semantic row among lexical rows but can never rank
one semantic row against another. Two facts at cosine 0.650 and 0.618 are
identical to the scorer; whatever orders them comes from the order the
nearest-neighbour search returned them in, not from a computed
difference. That is a property of a single shared constant, not a bug,
and it is the second structural limit beside the fact-row one below.

LIMITS THIS PROBE MEASURES, both properties of the lane rather than of any
value in it:
  * The 0.40 floor admits or rejects a paraphrase mostly according to how
    the stored FACT was worded. Same evening, same ten phrasings, four
    fact rows: 2/10, 6/10, 0/10, 6/10 clear it (tools/floor_matrix.py).
    What decides whether a memory is semantically findable is the wording
    the extractor chose when it wrote the fact, which nobody sees.
  * A row with no bm25 always takes the same relevance, so semantic rows
    are unrankable against each other (the third case here).

Neither the floor nor any scoring constant is touched here. The floor
below only mirrors the literal in Store._vec_recall so the margins can be
printed; the code that decides is the code under test.

What it needs, none of it in the test build:
  * the sqlite-vec package (pip install sqlite-vec) - the store loads
    vec0 into its own connection (Store._vec_ext)
  * onnxruntime and numpy
  * the all-MiniLM-L6-v2 ONNX export + tokenizer.json, in a directory
    holding exactly `model.onnx` and `tokenizer.json`, pointed at by
    SOLUS_EMBED_MODEL (or the module's own discovery path)
The model files this was measured with:
  model.onnx     sha256 6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452
  tokenizer.json sha256 be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037
Nothing here fetches anything: with no model or no package the lane is
off and the probe says so instead of pretending to measure it.

The transcripts beside this file are its output before and after the
extension fix (ff1bd8e), same script, same facts, same clock.
"""
import os
import struct
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from solus import embedding as embed          # noqa: E402
from solus.store import Store                # noqa: E402

DAY, NOW = 86400.0, 1_800_000_000.0          # injected clock, never the wall
FLOOR = 0.40          # mirrors the literal in Store._vec_recall; not a knob

# A case only exercises the midpoint if the lexical magnitudes actually
# differ. The corpora that failed this produced spreads around 1e-6 (five
# rows: every candidate at -0.0000; the verifier's: 0.000001), while the
# smallest spread among cases that do exercise it is 0.0104 (the marginal
# case, -0.4027 against -0.3923). 1e-3 sits three orders above the noise
# and one order below the smallest genuine spread, so it separates the two
# without needing to be tuned.
MIN_SPREAD = 1e-3

CASES = [
    {
        "label": "COMFORTABLE MARGIN (the headline)",
        "query": "when is my mother's birthday",
        "answer": "mum was born on the third of July",
        # a dozen facts, not five: bm25 is corpus-relative, and in a tiny
        # corpus every candidate scores about zero, which collapses the
        # magnitude spread and quietly hands the ranking to the rank-based
        # fallback instead of the midpoint this probe exists to watch.
        "facts": [
            "mum was born on the third of July",
            "birthday cards are in the top drawer",
            "my mother's car is due for a service",
            "the birthday dinner booking is under my name",
            "mother rang about the wedding in April",
            "the tax paperwork did get filed on the 4th",
            "Ravi fixed the bike chain in ten minutes",
            "the spare key is under the blue pot",
            "the broadband bill went up again",
            "I keep the drill in the shed",
            "the water tank was cleaned in May",
            "the chemist on FC Road opens at nine",
        ],
        "note": "the question and the answer share no word: 'mother' and "
                "'birthday' appear only in the wrong rows",
    },
    {
        "label": "MARGINAL (informative, not the headline)",
        "query": "what was that restaurant we went to",
        "answer": "dinner was at Malaka Spice, the Thai place on Lane 7",
        "facts": [
            "dinner was at Malaka Spice, the Thai place on Lane 7",
            "the new restaurant on FC Road takes card payments",
            "we went to the bank to sign the loan papers",
            "the tax paperwork did get filed on the 4th",
        ],
        "note": "a real paraphrase that sits %.3f above the %.2f floor"
                % (0.422 - 0.40, 0.40),
    },
    {
        "label": "TWO SEMANTIC ROWS (a limit, not a headline)",
        "query": "when is my mother's birthday",
        "answer": "mum was born on the third of July",
        "facts": [
            "mum was born on the third of July",
            "my aunt was born in June",
            "birthday cards are in the top drawer",
            "my mother's car is due for a service",
            "the tax paperwork did get filed on the 4th",
            "Ravi fixed the bike chain in ten minutes",
            "the spare key is under the blue pot",
            "the broadband bill went up again",
            "I keep the drill in the shed",
            "the water tank was cleaned in May",
            "the chemist on FC Road opens at nine",
            "the wedding photos are on the shared drive",
        ],
        "note": "two rows are semantically on topic - 'mum was born on the "
                "third of July' and 'my aunt was born in June' - and both "
                "take the same 0.5 relevance, so nothing in the score can "
                "rank one above the other; their order is the neighbour "
                "search's order",
    },
]


def run_case(case, data_dir):
    st = Store(data_dir)
    lane = st._vec_ready()
    print("\n=== %s ===" % case["label"])
    print("query: %s" % case["query"])
    print("note:  %s" % case["note"])
    if not lane:
        print("   lane OFF: no row gets a vector, so no semantic row can "
              "appear below and the two rankings must be identical")

    ids = [st.remember("fact", t, trust="owner", ts=NOW - DAY)
           for t in case["facts"]]
    st.db.commit()
    qv = embed.embed([case["query"]], data_dir)[0] if lane else None
    cos = {}
    for mid, t in (zip(ids, case["facts"]) if lane else []):
        pk = st.db.execute("SELECT emb FROM memory_vec WHERE id=?",
                           (mid,)).fetchone()
        if not pk:
            continue
        v = list(struct.unpack("<%df" % (len(pk[0]) // 4), pk[0]))
        cos[t] = embed.cosine(qv, v)
    if lane:
        for t in case["facts"]:
            mark = "  <<< ANSWER" if t == case["answer"] else ""
            print("   cos=%+.3f  %s%s" % (cos.get(t, float("nan")), t, mark))
        a = cos.get(case["answer"], 0.0)
        print("   answer margin over the %.2f floor: %+.3f"
              % (FLOOR, a - FLOOR))

    seen = []
    orig = Store._rank_recall

    def capture(self, rows, n_lex, limit, now):
        out = orig(self, rows, n_lex, limit, now)
        seen.append((list(rows), n_lex, list(out)))
        return out

    Store._rank_recall = capture
    try:
        for tag, missing in (("BEFORE midpoint (no-bm25 row scored as "
                              "worst)", 0.0), ("NOW midpoint", 0.5)):
            Store._MAG_MISSING_REL = missing
            st._vec_checked, st._vec_ok = False, None
            seen.clear()
            st.recall(case["query"], limit=6, now=NOW)
            rows, n_lex, ranked = seen[-1]
            print("\n-- %s (_MAG_MISSING_REL=%.2f) --" % (tag, missing))
            lex = [float(r["b"]) for r in rows if "b" in r.keys()]
            print("   %d lexical + %d semantic-lane rows (lexical_n=%d)"
                  % (len(lex), len(rows) - len(lex), n_lex))
            if lex:
                print("   bm25 spread: best %+.6f worst %+.6f"
                      % (max(lex), min(lex)))
                if max(lex) - min(lex) < MIN_SPREAD:
                    print("   DEGENERATE: spread %+.8f is below the %.0e "
                          "threshold - the magnitudes are noise, so this "
                          "case does not exercise the midpoint"
                          % (max(lex) - min(lex), MIN_SPREAD))
            for i, r in enumerate(ranked, 1):
                lane = "LEX" if "b" in r.keys() else "SEM"
                b = ("bm25=%+.6f" % float(r["b"])) if "b" in r.keys() \
                    else "bm25=none"
                mark = "  <<< ANSWER" if r["text"] == case["answer"] else ""
                print("  %d. [%s] %-13s %s%s"
                      % (i, lane, b, r["text"], mark))
    finally:
        Store._rank_recall = orig
    return lane


def main() -> int:
    data_dir = tempfile.mkdtemp(prefix="vecprobe-")
    st = Store(data_dir)
    print("embedding model available:", embed.available(data_dir))
    if not embed.available(data_dir):
        print("no model: set SOLUS_EMBED_MODEL to a directory holding "
              "model.onnx and tokenizer.json. Not measuring.")
        return 2
    print("_vec_ready():", st._vec_ready())
    try:
        print("vec_version():",
              st.db.execute("SELECT vec_version()").fetchone()[0])
    except Exception as e:
        print("vec_version(): FAILED ->", type(e).__name__)
    if not st._vec_ready():
        print("lane off: nothing below can show a semantic row. Every case "
              "runs on the lexical lane only.")
    for case in CASES:
        run_case(case, tempfile.mkdtemp(prefix="vecprobe-"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
