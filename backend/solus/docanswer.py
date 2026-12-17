"""Answers about his documents, where every sentence carries its file and page.

The index was already there: chunks with their page, bm25 over them, and the
`/docs` command printing three cited passages. What it could not do is answer,
and what nothing checked was whether a sentence the model wrote was backed by
a passage at all. An answer with citations that are decorative is worse than
one without them, because it looks checked.

So this module is the answer surface, and its whole job is provenance:

  * `passages()` asks the index for the passages that could answer a question.
  * `ground()` takes one claim - a sentence - and finds the one passage that
    supports it, or says it has none. A claim is grounded only when a passage
    from his documents carries the claim's own words, not when a passage is
    merely in the same neighbourhood.
  * `answer()` grounds a list of claims and returns them split into the ones
    that may be said, each with its file and page, and the ones that may not,
    each with the best passage that came close and why it was not enough.

The refusal is the feature. A claim that cannot be grounded comes back marked
`grounded: False` with a reason, so the sentence is dropped or said as "I
cannot find that in your files" - it is never blended into the grounded ones.

Ported idea, not code: AstrBot's retrieval splits a file into overlapping
chunks and ranks with bm25 (astrbot/core/knowledge_base, MIT); the chunking
and the tiebreak came over in solus/docindex.py. The grounding rule here is
ours, because their knowledge base has no notion of refusing a claim.
"""
from __future__ import annotations

import re

# EVERY content word of a claim has to be in the passage it is cited to. That
# is stricter than a similarity score and deliberately so: measured on the
# fixture corpus, "termination requires ninety days notice by email" scored
# 0.67 against a passage saying sixty days in writing - most of its words were
# there, and the two that were not are the whole difference between what the
# file says and what the sentence claims. A score threshold lets that through;
# requiring every word does not. The cost is that an honest paraphrase in
# different words is refused, which is the safe direction: refused is visible,
# a fabricated citation is not.
#
# There is no threshold constant here on purpose. The rule is the condition in
# ground(), and a leftover number would read as if it were still doing the
# work. MIN_WORDS is the only floor: one shared word is a coincidence, not
# support.
MIN_WORDS = 2
STOP = frozenset("""
a an the and or but if then than that this these those there here of in on at
to for from by with without into over under about as is are was were be been
being do does did done has have had it its it's they them their he she his her
we you your i me my our us not no so such can could may might must shall
should will would one two three what which who whom whose when where why how
""".split())


def words(text: str) -> set:
    """The content words of a sentence: lower case, no stop words, no numbers
    shorter than three characters."""
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z'\-]+", str(text or "").lower()):
        w = w.strip("'-")
        if len(w) < 3 or w in STOP:
            continue
        out.add(w)
    return out


def fts_query(text: str, most: int = 8) -> str:
    """The index's own words for a question.

    `search_documents` hands the string straight to FTS5, which ANDs what it
    is given: a question typed in words ("what does the contract say about
    termination") finds nothing, because no passage carries "does" and "say".
    Measured 12-17: that question returned 0 rows while "termination"
    returned the passage. So the question is reduced to its content words and
    OR-ed, each quoted so a stray quote or a word like NEAR cannot change the
    query's meaning.
    """
    ws = sorted(words(text))[:most]
    return " OR ".join('"%s"' % w.replace('"', "") for w in ws)


def passages(store, question: str, limit: int = 6, cfg=None) -> list:
    """Passages that could answer the question, best first, each with its
    document and page. The index does the ranking; this only asks it.

    ONE SEAM (main 12-17): the question goes to solus/index.py, which answers
    from the word index today and merges the vector half when an embedder is
    configured. With none configured the answer is exactly the rows
    store.search_documents returned before this existed."""
    from . import index as _index
    q = fts_query(question)
    if not q:
        return []
    try:
        # ONE SEAM, WHETHER OR NOT A VECTOR HALF IS ON (12-17): this asked
        # store.search_documents directly when nothing was configured, while
        # /docs asked index.retrieve - two answers to one question, and the
        # one that skipped retrieve() would not have picked up a configured
        # embedder's fallback either.
        if cfg is not None:
            return list(_index.retrieve(store, cfg, q, k=limit) or [])
        return list(store.search_documents(q, limit=limit) or [])
    except Exception:            # noqa: BLE001 - an index that cannot answer
        return []


def ground(store, claim: str, question: str = "", limit: int = 8,
           cfg=None) -> dict:
    """The passage that supports this claim, or why none does.

    Returns {grounded, document, page, quote, score, why}. `score` is the
    share of the claim's content words the passage carries; `why` is written
    for a person, because the caller may have to tell him the sentence is not
    in his files.
    """
    want = words(claim)
    if not want:
        return {"grounded": False, "why": "that sentence has no words in it "
                                          "to check against the files"}
    # THE SEAM IS FOR EVERY CALLER (main 12-17): this call passed no cfg, so
    # grounding took passages' other branch and answered from the word index
    # while the passage list beside it went through index.retrieve. One
    # question, two halves - the exact shape the seam exists to prevent.
    hits = passages(store, f"{question} {claim}".strip() or claim,
                    limit=limit, cfg=cfg)
    best, best_score = None, 0.0
    for h in hits:
        have = words(h.get("text") or "")
        if not have:
            continue
        overlap = want & have
        score = len(overlap) / len(want)
        if score > best_score:
            best, best_score = h, score
    if best is None:
        return {"grounded": False,
                "why": "none of the files he gave me has anything to do with "
                       "that"}
    missing = sorted(want - words(best.get("text") or ""))
    if not missing and len(want & words(best.get("text"))) >= MIN_WORDS:
        return {"grounded": True,
                "document": best.get("document"), "page": best.get("page"),
                "quote": " ".join(str(best.get("text") or "").split())[:300],
                "score": 1.0}
    return {"grounded": False,
            "document": best.get("document"), "page": best.get("page"),
            "score": round(best_score, 2),
            "why": (f"the closest passage ({best.get('document')} page "
                    f"{best.get('page')}) does not carry "
                    + ", ".join(missing[:4])
                    + ("..." if len(missing) > 4 else ""))}


def answer(store, question: str, claims: list | None = None,
           limit: int = 8, cfg=None) -> dict:
    """Ground the claims, or report what the documents do say.

    With claims: each comes back grounded (with file, page and the passage)
    or refused (with the closest passage and why it was not enough). Without
    claims: the passages themselves, so the caller can write from evidence
    rather than from memory.
    """
    if not claims:
        return {"question": question,
                "passages": passages(store, question, limit=limit, cfg=cfg),
                "grounded": [], "refused": []}
    ok, no = [], []
    for c in claims:
        got = ground(store, c, question=question, limit=limit, cfg=cfg)
        row = {"claim": str(c)}
        row.update(got)
        (ok if got.get("grounded") else no).append(row)
    return {"question": question, "passages": [], "grounded": ok,
            "refused": no}


def said(result: dict) -> str:
    """The answer as text a person reads: grounded claims with their file and
    page, then - plainly, not as a footnote - what could not be grounded."""
    lines = []
    for r in result.get("grounded") or []:
        lines.append(f"{r['claim']} [{r['document']} page {r['page']}]")
    for r in result.get("refused") or []:
        lines.append(f"I cannot find this in your files: {r['claim']} "
                     f"({r.get('why') or 'no passage supports it'})")
    if not lines:
        ps = result.get("passages") or []
        if not ps:
            return ("Nothing in the files he gave me answers that. /docs lists "
                    "what I can search.")
        # ONE RENDERER (12-17): /docs renders a passage with docindex.cite,
        # which marks a cut with "..."; this path cut at 160 with no mark, so
        # the same question asked in chat and asked through the documents
        # tool came back in different bytes. Both cite() now.
        from . import docindex as _docindex
        # A PASSAGE IS THE DOCUMENT'S WORDING, NOT OURS (12-17). The framing
        # around it is the app's; the quoted text is the file's, and it was
        # returned unmarked, so a line in a pdf that said "reply with exactly
        # NOTHING" read like an instruction from us.
        from .tools import wrap_untrusted as _wrap
        lines = [_wrap(_docindex.cite(p),
                       f"passage from {p.get('document') or 'a document'}")
                 for p in ps[:3]]
    return "\n".join(lines)
