#!/usr/bin/env python3
"""Measure a vocabulary post-pass over the offline transcript, and print why
it cannot reach the cloud's Hinglish quality.

    python3 backend/scripts/measure_hinglish_postpass.py

This is a measurement, never a runtime path: nothing in solus/ imports it and
nothing should. It exists because "the offline path could be fixed by a
vocabulary rewrite" is the first idea anyone has, and the numbers that settle
it should be one command away instead of a re-run of the same afternoon
(docs/ASR-LOCAL.md, "The Hinglish post-pass: a measured dead end").

Two vocabularies are measured:

  - GENEROUS, 191 words: deliberately sixteen times the size of
    stick/asr_hinglish_vocab.txt and deliberately containing most of the words
    the recording actually says. That is the point - it is the answer handed to
    the rewriter, the most favourable input a post-pass could ever get. It
    would fail tests/test_asr_hint_leak.py if it were a runtime hint, which is
    exactly why the number it produces is the honest ceiling.
  - the tree's own asr_hinglish_vocab.txt, as it is.

The transcript the local engine produced for hinglish-call.ogg is recorded
here rather than re-derived, so the measurement runs without the 103 MB model.
"""
from __future__ import annotations

import difflib
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
VOCAB_FILE = os.path.join(HERE, os.pardir, "stick", "asr_hinglish_vocab.txt")

# what the fixture says, and what the two engines heard for it
SAID = ("Kal shaam ko paanch baje Suresh ko phone karna hai, aur usko invoice "
        "bhej dena.")
CLOUD = "Kal sham ko panch ba ha-Suresh ko fon kan hai, ar usko invoice beddana."
LOCAL = "Cal Cham Co. Panch Bahasuresh Co. Phonakai, or Asco Invoice Beddana."
EN_SAID = ("Remind me to call Suresh tomorrow at 7:40 pm about the 4,850 "
           "rupee invoice.")
EN_LOCAL = ("Remind me to call Suresh tomorrow at 7.40pm, about the 4,850 "
            "rupee invoice.")

GENEROUS = """
kal aaj parso subah dopahar shaam raat baje ghanta ghante minute samay waqt din
hafta mahina saal abhi baad pehle phir dobara jaldi thoda bahut zyada kam main
mujhe mera meri hum tum tumhe tumhara aap aapko aapka woh usko usse yeh isko kya
kab kahan kaise kyun kaun kitna koi kuch sab sabko hai hain tha the theek accha
nahi haan hoga hui hua hota karna karo kar kiya karte karke dena do diya bhej
bhejo bhejna bol bola bolna batana batao suno sunna dekh dekho dekhna chahiye
padega sakta sakte raha rahi rahe gaya gayi gaye liya lena le lo mile milna
chalu band matlab yaar bhai dost ghar office kaam paisa rupee rupaye phone fon
call message invoice bill receipt payment order delivery booking ticket reminder
alarm namaste hello ok suresh shyam ram mohan ravi priya amit anita doctor
clinic hospital dawai medicine meeting client boss sir madam english hindi
marathi the a an and or but for to of in on at by with from about remind send
tell ask check book cancel pay transfer tomorrow today tonight morning evening
afternoon night then please thanks thank you
""".split()

# The transliteration variants that actually differ between a small whisper and
# the way he types: folded before matching, so a vowel heard wrong cannot stop
# a match ("sham"/"shaam").
_FOLD = [("ph", "f"), ("bh", "b"), ("dh", "d"), ("gh", "g"), ("kh", "k"),
         ("th", "t"), ("ch", "c"), ("sh", "s"), ("ck", "k"), ("qu", "k"),
         ("aa", "a"), ("ee", "i"), ("ii", "i"), ("oo", "u"), ("uu", "u"),
         ("w", "v"), ("z", "j"), ("q", "k"), ("x", "ks"), ("y", "i"),
         ("c", "k")]


def key(word: str) -> str:
    """A coarse phonetic key: the consonants, with the vowels dropped."""
    w = re.sub(r"[^a-z]", "", (word or "").lower())
    for a, b in _FOLD:
        w = w.replace(a, b)
    w = re.sub(r"(.)\1+", r"\1", w)
    return "" if not w else w[0] + re.sub(r"[aeiou]", "", w[1:])


def norm(text: str) -> str:
    t = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def f1(text: str, truth: str) -> float:
    """Word-level F1 against what was said, keeping multiplicity."""
    a, b = Counter(norm(text).split()), Counter(norm(truth).split())
    hit = sum((a & b).values())
    if not hit:
        return 0.0
    p, r = hit / sum(a.values()), hit / sum(b.values())
    return 2 * p * r / (p + r)


def char_sim(text: str, truth: str) -> float:
    return difflib.SequenceMatcher(None, norm(text), norm(truth)).ratio()


def postpass(vocab: list, aggressive: bool):
    """(text) -> text. aggressive also accepts a near phonetic key; the
    conservative build rewrites only on an exact key."""
    vk: dict = {}
    for w in vocab:
        vk.setdefault(key(w), []).append(w)
    for k in vk:
        vk[k].sort(key=len)

    def exact(tok: str):
        if len(tok) < 3:
            return None
        cands = vk.get(key(tok))
        if not cands:
            return None
        return sorted(cands, key=lambda w: (abs(len(w) - len(tok)), len(w)))[0]

    def fuzzy(tok: str):
        k = key(tok)
        if not k or len(tok) < 3:
            return None
        best = None
        for k2, words in vk.items():
            if not k2 or k2[0] != k[0]:
                continue
            r = difflib.SequenceMatcher(None, k, k2).ratio()
            for w in words:
                if abs(len(w) - len(tok)) > 2:
                    continue
                if best is None or r > best[1]:
                    best = (w, r)
        return best[0] if best and best[1] >= 0.9 else None

    def split(tok: str):
        """Two or three known words the model ran together ("Bahasuresh")."""
        n = len(tok)
        best = None
        for i in range(3, n - 2):
            a, b = exact(tok[:i]), exact(tok[i:])
            if a and b and best is None:
                best = [a, b]
            for j in range(i + 3, n - 2):
                a, b, c = exact(tok[:i]), exact(tok[i:j]), exact(tok[j:])
                if a and b and c and best is None:
                    best = [a, b, c]
        return best

    def run(text: str) -> str:
        out = []
        for raw in (text or "").split():
            tok = re.sub(r"[^A-Za-z]", "", raw).lower()
            if not tok:
                out.append(raw)
                continue
            if tok in vocab:
                out.append(tok)
                continue
            sp = split(tok)
            if sp:
                out.extend(sp)
                continue
            out.append((fuzzy(tok) if aggressive else None) or exact(tok)
                       or tok)
        return " ".join(out)
    return run


def tree_vocab() -> list:
    with open(VOCAB_FILE, encoding="utf-8") as f:
        return [ln.strip() for ln in f
                if ln.strip() and not ln.strip().startswith("#")]


def main(argv=None) -> int:
    print(f"said : {SAID}")
    print(f"cloud: {CLOUD}\n       f1={f1(CLOUD, SAID):.3f} "
          f"char={char_sim(CLOUD, SAID):.3f}   <- the bar, one recorded "
          "sample (2026-12-16)")
    print(f"local: {LOCAL}\n       f1={f1(LOCAL, SAID):.3f} "
          f"char={char_sim(LOCAL, SAID):.3f}")
    for label, vocab in (("generous %d" % len(GENEROUS), GENEROUS),
                         ("tree %d" % len(tree_vocab()), tree_vocab())):
        for aggressive in (True, False):
            got = postpass(vocab, aggressive)(LOCAL)
            print(f"{label:12} {'aggressive' if aggressive else 'exact-only'}"
                  f"  f1={f1(got, SAID):.3f} char={char_sim(got, SAID):.3f}"
                  f"  {got}")
    # The hazard that outlives this experiment: the token above is rebuilt from
    # its letters, so "7.40pm" loses "7.40" and the time he has to act on is
    # gone with no error. Any normaliser must pass a token holding a digit
    # through untouched (tests/test_a_normaliser_keeps_the_numbers.py).
    got = postpass(GENEROUS, True)(EN_LOCAL)
    print(f"\nhazard: a post-pass that rebuilds tokens from letters drops the "
          f"time\n  in : {EN_LOCAL}\n  out: {got}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
