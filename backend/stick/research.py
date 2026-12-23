"""Web research: several searches, the pages read, the parts that matter.

The loop is ported from gpt-researcher (assafelovic/gpt-researcher,
Apache-2.0), whose shape is: fan the question out into a few searches, drop
duplicate URLs, read the top pages concurrently, keep a minimum readable
length per page, cut each page down to the passages that answer the
question, and carry every source's URL beside the text taken from it. What
is NOT ported is its retrieval stack - LangChain, a paid search API and
embedding similarity - because Stick holds no accounts and runs on one core
(DESIGN roadmap 1, owner's rule: keyless only). Ranking here is term overlap
weighted by how rare the term is on the page, which needs no model, no key
and no embeddings.

The honest-failure half is the point of the module as much as the reading
is. Three states, never merged:

- read: the page answered and text was taken from it, so it can be cited.
- unreadable: it answered with a wall, a 404, a timeout, or no readable
  text. It is listed with that reason and contributes nothing.
- nothing: every page failed. The result says so and says what was tried.
  It never falls back to what the model already believes.

A caller can therefore check any sentence in an answer against the excerpt
it came from, and see for itself which URLs the run actually opened.
"""
from __future__ import annotations

from .words import words

import asyncio
import re
from dataclasses import dataclass, field

from . import webread

VERSION = "r1"

_TRACKING = re.compile(r"(?i)^(utm_[a-z]+|gclid|fbclid|msclkid|ref|ref_src|"
                       r"spm|igshid|mc_cid|mc_eid|yclid|si)$")


def norm_url(url: str) -> str:
    """The same page under one spelling: no fragment, no tracking params,
    no trailing slash, host lowercased."""
    import urllib.parse
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return str(url or "").strip()
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query,
                                                       keep_blank_values=True)
             if not _TRACKING.match(k)]
    path = parts.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((parts.scheme.lower(),
                                    parts.netloc.lower(), path,
                                    urllib.parse.urlencode(query), ""))


@dataclass
class Source:
    """One URL the run opened, and what it gave."""
    sid: str
    url: str
    title: str = ""
    ok: bool = False
    status: int = 0
    reason: str = ""
    chars: int = 0
    extractor: str = ""

    def line(self) -> str:
        if self.ok:
            return (f"[{self.sid}] {self.url} - {self.title or '(no title)'} "
                    f"(read {self.chars} chars of readable text)")
        return f"- {self.url} - {self.reason or 'nothing usable'}"


@dataclass
class Excerpt:
    """A contiguous slice of a page's own text, with the page it came from."""
    sid: str
    url: str
    text: str


@dataclass
class Brief:
    question: str
    queries: list = field(default_factory=list)
    provider: str = ""
    sources: list = field(default_factory=list)
    excerpts: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def read(self) -> list:
        return [s for s in self.sources if s.ok]

    @property
    def failed(self) -> list:
        return [s for s in self.sources if not s.ok]

    def used_urls(self) -> list:
        """The URLs an excerpt actually came from, in order."""
        seen, out = set(), []
        for e in self.excerpts:
            if e.url not in seen:
                seen.add(e.url)
                out.append(e.url)
        return out

    def render(self) -> str:
        return render(self)


def plan_queries(question: str, given=None, limit: int = 3) -> list:
    """The searches to run: the model's own when it named them, else the
    question and its content words. No hidden query rewriting - a reader can
    see every search that was made."""
    out: list[str] = []
    for q in (given or []):
        q = " ".join(str(q or "").split())
        if q and q not in out:
            out.append(q)
    if not out:
        q = " ".join(str(question or "").split())
        if q:
            out.append(q)
        words = webread.terms(question)
        if len(words) >= 2:
            kw = " ".join(words[:8])
            if kw and kw.lower() != q.lower() and kw not in out:
                out.append(kw)
    return out[:max(1, limit)]


_SEARCH_LINE = re.compile(r"^-\s*(.*?):\s*(https?://\S+)", re.S)


def parse_results(lines) -> list:
    """[(title, url)] from the search tool's own line shape."""
    out = []
    for ln in lines or []:
        m = _SEARCH_LINE.match(str(ln).strip())
        if not m:
            u = re.search(r"https?://\S+", str(ln))
            if u:
                out.append(("", u.group(0).rstrip(".,;)")))
            continue
        out.append((m.group(1).strip()[:140], m.group(2).rstrip(".,;)")))
    return out


async def research(question: str, cfg, *, queries=None, max_pages: int = None,
                   ctx=None, search_fn=None, read_fn=None,
                   rank_fn=None) -> Brief:
    """Search, read, excerpt. Never raises for a page or a search failure:
    each one is recorded on the Brief with its reason."""
    from . import search as search_mod
    question = " ".join(str(question or "").split())
    brief = Brief(question=question)
    limit = int(getattr(cfg, "research_queries_max", 3) or 3)
    brief.queries = plan_queries(question, queries, limit)
    if not brief.queries:
        brief.notes.append("no question and no queries, so nothing was searched")
        return brief
    search_fn = search_fn or search_mod.chain_search
    per_query: list = []
    for q in brief.queries:
        try:
            lines, who = await search_fn(q, cfg)
        except Exception as e:                              # noqa: BLE001
            brief.notes.append(
                f"the search for \"{q}\" failed (" + words(e) + "), so no "
                "result came from it")
            continue
        brief.provider = brief.provider or who
        if rank_fn is not None and lines:
            # Stick's own reranker: order a search's results by how many of
            # the question's words they actually mention, and say when none
            # do. A result nobody can connect to the question is dropped
            # rather than read and quoted (tools.rank_results).
            try:
                lines, note = rank_fn(q, lines)
            except Exception:                               # noqa: BLE001
                note = ""
            if note.startswith("OFF-TOPIC"):
                brief.notes.append(
                    f"the search for \"{q}\" matched nothing on topic, so "
                    "its results were not read")
                continue
            if note.startswith("WEAK MATCH"):
                brief.notes.append(f"the search for \"{q}\" was a weak "
                                   "match: read its pages with that in mind")
        hits = parse_results(lines)
        if not hits:
            brief.notes.append(f"the search for \"{q}\" returned no results")
        per_query.append(hits)
    # round robin across the queries: each search's best result gets a place
    # before any search's second does, so one chatty query cannot fill the run
    picked, seen = [], set()
    for rank in range(max((len(h) for h in per_query), default=0)):
        for hits in per_query:
            if rank >= len(hits):
                continue
            title, url = hits[rank]
            key = norm_url(url)
            if not key or key in seen:
                continue
            seen.add(key)
            picked.append((title, url))
    cap = int(max_pages or getattr(cfg, "research_pages_max", 4) or 4)
    picked = picked[:max(1, cap)]
    if not picked:
        brief.notes.append("no page was opened: the searches gave no usable "
                           "result to read")
        return brief
    read_fn = read_fn or webread.read_page
    sem = asyncio.Semaphore(max(1, int(getattr(cfg, "research_concurrency",
                                               3) or 3)))
    timeout = float(getattr(cfg, "research_timeout_s", 20.0) or 20.0)

    async def one(title, url):
        async with sem:
            page = await read_fn(url, timeout=timeout)
        return title, page

    pages = await asyncio.gather(*(one(t, u) for t, u in picked))
    budget_each = int(getattr(cfg, "research_chars_per_page", 3000) or 3000)
    budget_all = int(getattr(cfg, "research_chars_total", 12000) or 12000)
    used = 0
    for i, (title, page) in enumerate(pages, start=1):
        sid = f"S{i}"
        src = Source(sid=sid, url=page.url, title=page.title or title,
                     ok=page.ok, status=page.status, reason=page.reason,
                     chars=page.chars, extractor=page.extractor)
        brief.sources.append(src)
        if not page.ok:
            continue
        left = budget_all - used
        if left <= 200:
            src.ok = True
            brief.notes.append(f"{sid} was read but not quoted: the research "
                               "budget was already used up")
            continue
        take = min(budget_each, left)
        for p in webread.passages(page.text, question, budget=take,
                                  max_n=6):
            brief.excerpts.append(Excerpt(sid=sid, url=page.url,
                                          text=p["text"]))
            used += len(p["text"])
    return brief


def render(brief: Brief) -> str:
    """The result a worker reads: the question, the searches that were made,
    each page's text with its URL, and what could not be read."""
    out = [f"RESEARCH: {brief.question}"]
    if brief.queries:
        out.append("Searches made: "
                   + " | ".join(f"\"{q}\"" for q in brief.queries)
                   + (f" (via {brief.provider})" if brief.provider else ""))
    for n in brief.notes:
        out.append(f"Note: {n}")
    if brief.read:
        out.append("")
        out.append(f"READ ({len(brief.read)} of {len(brief.sources)} pages "
                   "opened). Each excerpt is the page's own text:")
        for src in brief.read:
            out.append("")
            out.append(src.line())
            # AN EXCERPT IS THE PAGE'S TEXT (12-17). The question, the
            # searches and the source line are ours; the passage between them
            # is the page's, and it is marked as data so a sentence in a page
            # cannot read like an instruction from the app.
            from .tools import wrap_untrusted as _wrap
            _body = "\n".join("  " + e.text.replace("\n", "\n  ")
                              for e in brief.excerpts if e.sid == src.sid)
            if _body:
                out.append(_wrap(_body, f"excerpt from {src.url}"[:120]))
    else:
        out.append("")
        out.append("NOTHING WAS READ: no page gave usable text, so there is "
                   "nothing here to answer from.")
    if brief.failed:
        out.append("")
        out.append(f"COULD NOT READ ({len(brief.failed)}):")
        for src in brief.failed:
            out.append(src.line())
    out.append("")
    out.append("Every excerpt above is text read from the URL printed above "
               "it. Nothing here comes from memory. A claim that is not in an "
               "excerpt is unverified: say so, or drop it.")
    urls = brief.used_urls()
    if urls:
        out.append("Sources for the answer (the pages actually quoted):")
        out.extend(urls)
    return "\n".join(out)


# ------------------------------------------------------------------ the check
def check(brief, claims) -> dict:
    """Each claim, against the excerpts this run actually read.

    ROW 65 (main 12-17): "a cross-check for claims that rest on a single page".
    One page is not corroboration - a single page can be wrong, stale, or the
    only one saying it - so a claim carried by exactly one page comes back
    grounded AND flagged as resting on one source, rather than as verified.
    A claim no excerpt carries is refused with the words it was missing, the
    same way docanswer.ground refuses a sentence that is not in his files.

    Scoring is docanswer's own rule (its content words, all of them, at least
    MIN_WORDS of them), so a claim checked here and a claim checked against
    his documents are judged by one standard rather than two.

    THE FIGURE IS PART OF THE CHECK (12-19). docanswer.words() keeps letters
    only, so "the Pixel 9 costs 1299 dollars" and a page saying "The Pixel 9
    costs 799 dollars" reduce to the same words: the claim came back carried,
    flagged as one source, and never refused, with a price the page does not
    state. Every figure in a claim must now be one the pages that carry it
    state, compared by value and unit rather than by spelling (figures.py), so
    a page saying 799 refuses a claim saying 1299 while "$1,299", "USD 1299"
    and "1,299 dollars" all satisfy each other. A claim whose figure no cited
    page states is refused with both figures named, not passed through with a
    one-source warning.
    """
    from . import docanswer as _da
    from . import figures as _fig
    excerpts = brief.excerpts or []
    ex_figs = {id(e): _fig.figures(e.text) for e in excerpts}
    out = {"grounded": [], "refused": []}
    for claim in claims or []:
        text = " ".join(str(claim or "").split())
        if not text:
            continue
        mine = _fig.figures(text)
        want = _da.words(text)
        for f in mine:
            # a unit is the figure's, not the sentence's: "12.5 percent"
            # against a page writing "12.5%" is one figure in two notations
            want = want - (_da.words(f.text) & _fig.UNIT_WORDS)
        if not want and not mine:
            out["refused"].append({
                "claim": text,
                "why": "that sentence has no words in it to check against "
                       "the pages read"})
            continue
        if want:
            hits = [e for e in excerpts if want <= _da.words(e.text)]
        else:
            # a claim that is nothing but a figure ("1299 dollars"): the pages
            # that state it, with no words to narrow them further
            hits = [e for e in excerpts
                    if all(any(_fig.same(f, g) for g in ex_figs[id(e)])
                           for f in mine)]
        sids = []
        for e in hits:
            if e.sid not in sids:
                sids.append(e.sid)
        if sids:
            pool = [(e.sid, g) for e in excerpts if e.sid in sids
                    for g in ex_figs[id(e)]]
            bad = [f for f in mine
                   if not any(_fig.same(f, g) for _sid, g in pool)]
            if bad:
                out["refused"].append({
                    "claim": text,
                    "sid": sids[0],
                    "url": next((e.url for e in hits if e.sid == sids[0]), ""),
                    "why": _figure_why(bad[0], _nearest(bad[0], pool), sids),
                    "figures": [f.text for f in mine],
                    "mismatched": [f.text for f in bad]})
                continue
            pairs = []
            for f in mine:
                for sid, g in pool:
                    if _fig.same(f, g):
                        pairs.append({"claim": f.text, "source": g.text,
                                      "sid": sid})
                        break
            out["grounded"].append({
                "claim": text,
                "sids": sids,
                "urls": [e.url for e in hits if e.url][:len(sids) or 1],
                "single": len(sids) == 1,
                "figures": pairs})
            continue
        if not want:
            pool = [(e.sid, g) for e in excerpts for g in ex_figs[id(e)]]
            out["refused"].append({
                "claim": text,
                "figures": [f.text for f in mine],
                "mismatched": [f.text for f in mine],
                "why": _figure_why(mine[0], _nearest(mine[0], pool),
                                   [e.sid for e in excerpts] or [""])})
            continue
        best, best_score = None, 0.0
        for e in excerpts:
            have = _da.words(e.text)
            if not have:
                continue
            score = len(want & have) / len(want)
            if score > best_score:
                best, best_score = e, score
        missing = sorted(want - _da.words(best.text)) if best else sorted(want)
        out["refused"].append({
            "claim": text,
            "sid": best.sid if best else "",
            "url": best.url if best else "",
            "score": round(best_score, 2),
            "why": ("none of the pages read has anything to do with that"
                    if best is None else
                    "the closest excerpt (" + best.sid + ") does not carry "
                    + ", ".join(missing[:4])
                    + ("..." if len(missing) > 4 else ""))})
    return out


def _nearest(fig, pool):
    """The cited figure closest to this one, so a refusal can name it."""
    same_kind = [p for p in pool if p[1].kind == fig.kind]
    if not same_kind:
        return None
    if fig.value is None:
        return same_kind[0]
    return min(same_kind, key=lambda p: abs((p[1].value or 0) - fig.value))


def _figure_why(fig, near, sids) -> str:
    """Why a claim with a figure is refused: both numbers, and the page."""
    where = ", ".join(sids)
    if near is None:
        return ("the claim states %s, and the page cited (%s) states no "
                "figure of that kind" % (fig.text, where))
    return ("the claim states %s, but the page cited (%s) says %s"
            % (fig.text, near[0], near[1].text))


def render_claims(result: dict) -> str:
    """The check as text a person reads: what is carried, what is not, and
    which of the carried claims stand on one page alone."""
    grounded = result.get("grounded") or []
    refused = result.get("refused") or []
    if not grounded and not refused:
        return ""
    lines = ["CLAIM CHECK (each sentence checked against the excerpts above):"]
    for r in grounded:
        where = ", ".join(r.get("sids") or [])
        lines.append(f"- carried: {r['claim']} [{where}]")
        if r.get("figures"):
            lines.append("  figures: " + "; ".join(
                "%s = %s's \"%s\"" % (f["claim"], f["sid"], f["source"])
                for f in r["figures"]))
        if r.get("single"):
            lines.append("  RESTS ON ONE PAGE: nothing else that was read says "
                         "this, so it is one source and not corroboration.")
    for r in refused:
        lines.append(f"- not in the pages read: {r['claim']} "
                     f"({r.get('why') or 'no excerpt supports it'})")
    return "\n".join(lines)
