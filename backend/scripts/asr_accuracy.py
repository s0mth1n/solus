#!/usr/bin/env python3
"""How well does the transcriber hear him: word accuracy per recorded case,
with the three things a transcript must not get wrong counted separately.

Reads tests/fixtures/voice/recorded.json, which holds real responses from the
service for the real ogg fixtures beside it ('said' is the truth the audio
speaks, 'heard' is what came back for the request this code builds).

    python3 scripts/asr_accuracy.py            # table
    python3 scripts/asr_accuracy.py --json

No audio is sent: this measures a recorded response against its transcript.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
RECORDED = os.path.join(BACKEND, "tests", "fixtures", "voice", "recorded.json")


def tokens(text: str) -> list:
    return re.sub(r"[^\w\s]", " ", str(text).lower()).split()


def word_errors(said: str, heard: str) -> tuple[int, int]:
    """Word-level edit distance against the number of words he said."""
    a, b = tokens(said), tokens(heard)
    prev = list(range(len(b) + 1))
    for i, wa in enumerate(a, 1):
        cur = [i]
        for j, wb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (wa != wb)))
        prev = cur
    return prev[-1], len(a)


def digits(text: str) -> list:
    """The numbers he said, with separators that are typography rather than
    meaning removed: 4,850 and 4850 are the same number, and so are 7:40 and
    7.40. A metric that counts those as errors measures punctuation."""
    out = []
    for m in re.finditer(r"\d[\d.,:]*\d|\d", str(text)):
        out.append(re.sub(r"[,.:]", "", m.group(0)))
    return out


def case(name: str, said: str, heard: str) -> dict:
    err, n = word_errors(said, heard)
    return {"case": name, "words": n, "errors": err,
            "accuracy": round(1 - err / n, 3) if n else 0.0,
            "digits_said": digits(said), "digits_heard": digits(heard),
            "digits_kept": digits(said) == digits(heard),
            "said": said, "heard": heard}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="asr_accuracy.py")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    data = json.load(open(RECORDED, encoding="utf-8"))
    rows = [case(k, v["said"], v["heard"]) for k, v in data.items()
            if isinstance(v, dict) and "said" in v and "heard" in v]
    if a.json:
        print(json.dumps(rows, indent=1))
        return 0
    for r in rows:
        print(f"{r['case']}: {100 * r['accuracy']:.0f}% of words right "
              f"({r['errors']} errors in {r['words']})"
              f"  digits {'kept' if r['digits_kept'] else 'CHANGED'}")
        print(f"   said : {r['said']}")
        print(f"   heard: {r['heard']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
