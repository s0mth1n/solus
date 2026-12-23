"""How much of the 0.40 cosine floor's bite is the fact row, and how much
is the question?

Same ten phrasings of "where did we eat", measured against four fact rows
that all describe the same real evening. The floor is a literal in
Store._vec_recall; this measures its behaviour and changes nothing.

The answer matters because two honest measurements disagreed - one fact
row cleared the floor on 1 of 8 phrasings, another on 7 of 8 - and both
were reported as if they described the lane. They describe their own fact
row. Run: `python3 tools/floor_matrix.py` with STICK_EMBED_MODEL set to a
directory holding model.onnx and tokenizer.json.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from stick import embedding as embed          # noqa: E402

FLOOR = 0.40          # mirrors the literal in Store._vec_recall; not a knob

FACTS = [
    ("terse third-person",
     "dinner was at Malaka Spice, the Thai place on Lane 7"),
    ("fuller first-person",
     "we had dinner at the Malaka Spice restaurant on Lane 7 last Tuesday"),
    ("note-like fragment",
     "Malaka Spice, Lane 7 - Thai"),
    ("sentence echoing the question",
     "the restaurant we went to for dinner was Malaka Spice on Lane 7"),
]
QUERIES = [
    "where did we eat", "where did we eat last night",
    "which restaurant did we pick", "what did we have for the evening meal",
    "where did we go out to eat", "what was that restaurant we went to",
    "where did we have our evening meal",
    "which place did we book for the evening",
    "remind me where we dined", "where did we go for dinner",
]


def main() -> int:
    data_dir = os.environ.get("STICK_EMBED_MODEL") or "."
    if not embed.available(data_dir):
        print("no model: set STICK_EMBED_MODEL to a directory holding "
              "model.onnx and tokenizer.json. Not measuring.")
        return 2
    qvecs = [(q, embed.embed([q], data_dir)[0]) for q in QUERIES]
    for name, fact in FACTS:
        fv = embed.embed([fact], data_dir)[0]
        rows = [(embed.cosine(qv, fv), q) for q, qv in qvecs]
        over = sum(1 for c, _ in rows if c >= FLOOR)
        print("\n%-32s clears %.2f on %d/%d" % (name, FLOOR, over, len(rows)))
        print("   %s" % fact)
        for c, q in sorted(rows, reverse=True):
            print("   %+.3f %s %s" % (c, "PASS" if c >= FLOOR else "fail", q))
    return 0


if __name__ == "__main__":
    sys.exit(main())
