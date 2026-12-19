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
    merely in the same neighbourhood. A figure in the claim is one of those
    words and is compared by value and unit rather than by spelling, so a page
    reading 412.50 does not carry a sentence saying 900 (figures.py).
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
# A FIGURE IS A WORD OF THAT KIND (12-19). "Every content word" was only ever
# the letters, because words() keeps [A-Za-z] and a digit cannot match it, so
# a number was in no comparison at all: "the invoice total was 900 pounds"
# against a page reading "the invoice total was 412.50 pounds" reduced to the
# same word set, came back grounded, and was cited to a page stating a
# different number. That is the one shape a citation must never take, so a
# claim's figures are compared with the passage's figures by value and unit
# (figures.py) on top of the word rule - the same comparison research.check
# makes for a web claim and receipt.check makes for a printed total.
#
# WHAT THIS STILL DOES NOT CATCH (12-19), measured on the same reproduction:
# a number spelled as a word. "Payment is due within two days" against a page
# saying thirty days is grounded today, because one/two/three are in STOP and
# figures.py reads digits, so "two" is in neither comparison. The word rule
# does catch sixty against ninety - that is the example above - but not the
# small spellings. And a question that is only a number finds no passage at
# all, because fts_query is built from words(): passages("4471") is empty
# while store.search_documents("4471") returns the row. Both are the same
# root cause as the defect this fixes (a number that cannot enter the
# comparison) and neither is fixed here; they are reported rather than
# widened into this change.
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
    from . import docindex as _docindex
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
        return list(_docindex.prefer_named(
            store, question, list(store.search_documents(q, limit=limit) or [])))
    except Exception:            # noqa: BLE001 - an index that cannot answer
        return []


def ground(store, claim: str, question: str = "", limit: int = 8,
           cfg=None) -> dict:
    """The passage that supports this claim, or why none does.

    Returns {grounded, document, page, quote, score, why}. `score` is the
    share of the claim's content words the passage carries; `why` is written
    for a person, because the caller may have to tell him the sentence is not
    in his files.

    A figure is compared, not read past (12-19): every figure in the claim
    has to be one the passage states, by value and unit, so 412.50, 412.5 and
    "£412.50" are one figure and 900 is not it. A unit word the claim's
    own figure carries ("pounds" in "412.50 pounds") is the figure's word,
    not a second thing the page must say, so a page writing "£412.50" states
    that claim without the word "pounds".
    """
    from . import figures as _fig
    want = words(claim)
    mine = _fig.figures(claim)
    if not want and not mine:
        return {"grounded": False, "why": "that sentence has no words in it "
                                          "to check against the files"}
    # a unit is the figure's, not the sentence's: the word check below is
    # about the figure's value, and figures.py compares that
    unit_words = set()
    for f in mine:
        unit_words |= words(f.text) & _fig.UNIT_WORDS
    # THE SEAM IS FOR EVERY CALLER (main 12-17): this call passed no cfg, so
    # grounding took passages' other branch and answered from the word index
    # while the passage list beside it went through index.retrieve. One
    # question, two halves - the exact shape the seam exists to prevent.
    hits = passages(store, f"{question} {claim}".strip() or claim,
                    limit=limit, cfg=cfg)
    best, best_score = None, 0.0
    stated, stated_score = None, 0.0
    for h in hits:
        text = h.get("text") or ""
        have = words(text)
        if not have:
            continue
        score = (len(want & have) / len(want)) if want else 0.0
        if best is None or score > best_score:
            best, best_score = h, score
        # the passage to cite is the one that states the figures, even when
        # another passage shares more of the sentence's words
        if not _fig.missing(mine, _fig.figures(text)):
            if stated is None or score > stated_score:
                stated, stated_score = h, score
    if best is None:
        return {"grounded": False,
                "why": "none of the files he gave me has anything to do with "
                       "that"}
    if stated is not None:
        best, best_score = stated, stated_score
    text = best.get("text") or ""
    have = words(text)
    gone = _fig.missing(mine, _fig.figures(text))
    # a word the claim's own figure carries ("thirty" in "thirty days",
    # "pounds" in "412.50 pounds") is the figure's word: the figure check
    # above is what decides whether the page states it, so naming it again as
    # a missing word would report the same thing twice and refuse a true
    # sentence for a spelling the figure already covers
    fig_words = set()
    for f in mine:
        fig_words |= words(f.text)
    missing = [w for w in sorted(want - have)
               if w not in unit_words and w not in fig_words]
    # support is what the passage shares with the claim: its words, and a
    # figure it states exactly. A claim that is nothing but a figure it
    # states ("412.50 pounds" against a page writing "£412.50") is supported
    # by that figure, the way research.check grounds a bare "1299 dollars".
    support = len(want & have) + (len(mine) - len(gone))
    if (not missing and not gone
            and (support >= MIN_WORDS
                 or (mine and not (want - unit_words)))):
        return {"grounded": True,
                "document": best.get("document"), "page": best.get("page"),
                "quote": " ".join(text.split())[:300],
                "score": 1.0}
    lacks = []
    for f in gone:
        near = _fig.nearest(f, _fig.figures(text))
        lacks.append(f"{f.text} (it says {near.text.rstrip('.,')})"
                     if near else f.text)
    lacks += missing
    return {"grounded": False,
            "document": best.get("document"), "page": best.get("page"),
            "score": round(best_score, 2),
            "why": (f"the closest passage ({best.get('document')} page "
                    f"{best.get('page')}) does not carry "
                    + ", ".join(lacks[:4])
                    + ("..." if len(lacks) > 4 else ""))}


def answer(store, question: str, claims: list | None = None,
           limit: int = 8, cfg=None) -> dict:
    """Ground the claims, or report what the documents do say.

    With claims: each comes back grounded (with file, page and the passage)
    or refused (with the closest passage and why it was not enough). Without
    claims: the passages themselves, so the caller can write from evidence
    rather than from memory.
    """
    if not claims:
        got = passages(store, question, limit=limit, cfg=cfg)
        out = {"question": question, "passages": got,
               "grounded": [], "refused": []}
        # A FILE THE QUESTION NAMES THAT HAS NOTHING TO SAY (12-19): its
        # passage led and the one that answered came second, with nothing
        # saying which was which. The named file still comes first, but when
        # it is silent about the question that is said plainly rather than
        # left for him to notice.
        from . import docindex as _docindex
        named = _docindex.named_documents(store, question)
        if named:
            out["named"] = named
            # "answered" means the named file says something about the part of
            # the question that is not its own name: a passage that came back
            # only because it carries the file's name words is not an answer
            asked = words(question)
            for n in named:
                asked -= words(n)
            # THE NAMED FILE GETS ITS OWN LOOK BEFORE IT IS CALLED SILENT
            # (12-19): prefer_named only reorders what retrieval returned, so
            # a file that ranked out was reported as saying nothing about a
            # question it in fact answers.
            extra = _docindex.passages_in(
                store, named, asked,
                score=lambda text: len(asked & words(text)))
            if extra:
                got = extra + [p for p in got
                               if p.get("document") not in named]
                for p in got:
                    p.pop("other_file", None)
                    if p.get("document") not in named:
                        p["other_file"] = True
                out["passages"] = got
            named_hits = [p for p in got if p.get("document") in named]
            other_hits = [p for p in got if p.get("document") not in named]
            mine, theirs = set(), set()
            for p in named_hits:
                mine |= (asked & words(p.get("text") or ""))
            for p in other_hits:
                theirs |= (asked & words(p.get("text") or ""))
            out["named_answered"] = bool(mine) or not asked
            # the words another file carries and the named one does not: what
            # the named file is silent about, when it is silent
            if asked and named_hits and other_hits and len(theirs) > len(mine):
                out["named_silent_on"] = sorted(theirs - mine,
                                            key=lambda w: question.lower().find(w))[:3]
        return out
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
        lead = ""
        if result.get("named") and not result.get("named_answered"):
            lead = ("%s says nothing about that. The passage below is from "
                    "another file.\n" % ", ".join(result["named"]))
        elif result.get("named_silent_on"):
            lead = ("%s does not mention %s. The passage below is from "
                    "another file.\n" % (", ".join(result["named"]),
                                          ", ".join(result["named_silent_on"])))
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
        if lead:
            lines.insert(0, lead.rstrip("\n"))
    return "\n".join(lines)
