"""Read one page the way a person does: the article, not the chrome.

The fetch shape is ported from gpt-researcher's scraper
(assafelovic/gpt-researcher, Apache-2.0): one URL in, one record out, a
minimum readable length below which the page counts as giving nothing,
duplicate URLs dropped, and a page that failed recorded with its reason
instead of being returned as an empty string. That record is what makes a
citation checkable - a URL and the text that was actually read from it.

Main-content selection is trafilatura (adbar/trafilatura, Apache-2.0) when
the package is installed. Solus runs on a 1 core / 2 GB box and must still
read a page when it is not, so the stdlib fallback ports the block-scoring
and sibling-merge rules of Mozilla Readability (mozilla/readability,
Apache-2.0): score every block by its own text and punctuation, hand the
score up to its parent and grandparent, take the best-scoring container and
pull in its qualifying siblings. Provenance rows: docs/PROVENANCE.md.

Three rules shape the failure side, because a wrong "read" is worse than a
plain "could not":

1. A page that did not answer is not a page that answered emptily. The two
   carry different reasons (network vs HTTP status vs no readable text).
2. A wall, a consent interstitial and a script-built shell are named as
   such. None of them is text to reason from.
3. Nothing is filled in. A Page with ok=False carries no text at all, so a
   caller cannot accidentally quote it.
"""
from __future__ import annotations

from . import egress
from .words import words

import asyncio
import re
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser

import httpx

from . import netpolicy

VERSION = "w1"

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
MIN_TEXT = 120          # below this a page gave nothing readable
MAX_BYTES = 4_000_000   # a page bigger than this is not an article
FETCH_DEADLINE = 25.0   # whole call, retries included
RETRY_DELAYS = (0.6, 1.6)


class ReadError(Exception):
    """The page could not be read, for the reason the message names."""


@dataclass
class Page:
    """One URL, one record: what was read from it or why nothing was."""
    url: str
    final_url: str = ""
    status: int = 0
    ok: bool = False
    title: str = ""
    byline: str = ""
    published: str = ""
    text: str = ""
    extractor: str = ""
    reason: str = ""
    elapsed_ms: int = 0

    @property
    def chars(self) -> int:
        return len(self.text or "")

    def why(self) -> str:
        """One plain clause for a report: what this URL gave, or refused."""
        if self.ok:
            return f"read {self.chars} chars"
        return self.reason or "nothing usable"


# --------------------------------------------------------------- fetching
_NET_ERRORS = (httpx.TimeoutException, httpx.ConnectError,
               httpx.NetworkError, httpx.RemoteProtocolError,
               httpx.TooManyRedirects)


async def _get(url: str, timeout: float):
    """GET with backoff on the transient failures only. A 404 is an answer,
    not a reason to retry, so it returns here and is classified later.

    THROUGH EGRESS, BECAUSE THESE URLs COME FROM SEARCH RESULTS (12-17). This
    was a bare httpx client with follow_redirects on, and `read_page` checked
    only the domain policy - which returns nothing for a private address
    (measured: netpolicy.blocked is "" for 127.0.0.1, 10.1.2.3, 169.254.169.254
    and localhost). A hostile search result pointing at the metadata address
    was read and quoted into the research text. guarded_get applies the address
    rule to the URL and to every redirect hop, and pins the address it judged.
    """
    last: Exception | None = None
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            r = await egress.guarded_get(
                url, timeout=timeout, headers={"User-Agent": UA})
            if r.status_code in (429, 500, 502, 503, 504) \
                    and attempt < len(RETRY_DELAYS):
                await asyncio.sleep(RETRY_DELAYS[attempt])
                continue
            return r
        except _NET_ERRORS as e:
            last = e
            if attempt < len(RETRY_DELAYS):
                await asyncio.sleep(RETRY_DELAYS[attempt])
    raise last if last is not None else ReadError("no answer")


def status_reason(status: int) -> str:
    """The plain words for an HTTP status, as a report would say them."""
    fixed = {
        401: "the site wants a login (HTTP 401)",
        403: "the site refused the request (HTTP 403)",
        404: "the page is not there (HTTP 404)",
        410: "the page is gone (HTTP 410)",
        429: "the site is rate-limiting requests (HTTP 429)",
        451: "the page is blocked for legal reasons (HTTP 451)",
    }
    if status in fixed:
        return fixed[status]
    if 500 <= status < 600:
        return f"the site failed on its side (HTTP {status})"
    if 400 <= status < 500:
        return f"the site answered HTTP {status}"
    return f"HTTP {status}"


async def read_page(url: str, *, timeout: float = 20.0,
                    readable: bool = True) -> Page:
    """Fetch one URL and return the record: text when it was read, the
    reason when it was not. Never raises for a page-level failure."""
    page = Page(url=url)
    # OFF THE LOOP: the check resolves the name, and getaddrinfo blocks the
    # whole event loop while it waits (12-17, the same freeze browser.py's
    # acheck_url exists for)
    why = await egress.acheck(url)
    if why:
        page.reason = f"blocked by the domain policy: {why}"
        return page
    started = time.monotonic()
    try:
        r = await asyncio.wait_for(_get(url, timeout), timeout=FETCH_DEADLINE)
    except egress.EgressRefused as e:
        page.reason = "refused: " + e.why
        return page
    except (asyncio.TimeoutError, TimeoutError):
        # the same correction as the web_fetch tool's own deadline line:
        # two causes on the far side, and ours left out (12-17)
        page.reason = (f"it did not answer within {int(FETCH_DEADLINE)}s. "
                       "That can be the site being slow or unreachable, or "
                       "my own deadline running out first")
        return page
    except _NET_ERRORS as e:
        page.reason = "it could not be reached (" + words(e) + ")"
        return page
    except Exception as e:                                  # noqa: BLE001
        page.reason = "it could not be reached (" + words(e) + ")"
        return page
    page.elapsed_ms = int((time.monotonic() - started) * 1000)
    page.status = int(getattr(r, "status_code", 0) or 0)
    try:
        page.final_url = str(r.url or url)
    except Exception:                       # a response with no request set
        page.final_url = url
    if page.status >= 400:
        page.reason = status_reason(page.status)
        return page
    ctype = str((getattr(r, "headers", {}) or {}).get("content-type", ""))
    body = r.text if hasattr(r, "text") else ""
    if ctype and not re.search(r"(?i)(text/|html|xml|json)", ctype):
        page.reason = f"it is not a web page (content-type {ctype.split(';')[0]})"
        return page
    if len(body) > MAX_BYTES:
        body = body[:MAX_BYTES]
    from .pageparse import page_text as _page_text
    whole = _page_text(body)                  # the page in a browser's shape
    title, text, extractor = extract_readable(body, page.final_url) \
        if readable else (_title_of(body), whole, "page_text")
    page.title = title or _title_of(body)
    page.extractor = extractor
    from .browser import blocked_reason as _blocked_reason
    try:
        wall = _blocked_reason(page.title, page.final_url, whole)
    except Exception:
        wall = ""
    if wall:
        page.reason = f"it is a challenge or consent wall ({wall}), not the page"
        return page
    if not (text or "").strip():
        page.reason = ("it came back with no readable text (built by a "
                       "script, or held behind a wall)")
        return page
    if len(text.strip()) < MIN_TEXT:
        page.reason = (f"it came back with almost no readable text "
                       f"({len(text.strip())} chars)")
        return page
    page.text = text
    page.ok = True
    return page


def _title_of(html: str) -> str:
    from html import unescape
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", str(html or ""))
    return unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""


# ------------------------------------------------------------ extraction
def extract_readable(html: str, url: str = "") -> tuple[str, str, str]:
    """(title, text, extractor) for a page. The text is the article, with
    the chrome the page wrapped it in removed; '' when nothing could be
    read, so the caller says so instead of quoting the shell."""
    body = str(html or "")
    title, text, byline, published = "", "", "", ""
    try:
        import trafilatura
        md = trafilatura.extract_metadata(body)
        if md is not None:
            title = (getattr(md, "title", "") or "").strip()
            byline = (getattr(md, "author", "") or "").strip()
            published = (getattr(md, "date", "") or "").strip()
        text = trafilatura.extract(
            body, url=url or None, include_comments=False,
            include_tables=True, favor_recall=True,
            output_format="txt") or ""
        text = _tidy(text)
        if len(text) >= MIN_TEXT:
            return title or _title_of(body), text, "trafilatura"
    except Exception:                                       # noqa: BLE001
        pass                     # not installed, or this page defeats it
    text = _tidy(_readability_text(body))
    if len(text) >= MIN_TEXT:
        return title or _title_of(body), text, "readability"
    sd, kind = structured_text(body)
    if kind == "structured_data" and len(sd) >= MIN_TEXT:
        return title or _title_of(body), sd, "structured_data"
    from .pageparse import page_text as _page_text
    return title or _title_of(body), _page_text(body), "page_text"


# ------------------------------------------- structured data (12-19)
_LD = re.compile(r"(?is)<script[^>]+type=[\"']?application/ld\+json[^>]*>"
                 r"(.*?)</script>")
_META = re.compile(r"(?is)<meta\b[^>]*>")
_DESC_NAMES = ("og:description", "description", "twitter:description")


def _ld_bodies(node, out: list) -> None:
    if isinstance(node, list):
        for x in node:
            _ld_bodies(x, out)
    elif isinstance(node, dict):
        body = node.get("articleBody")
        if isinstance(body, str) and body.strip():
            out.append(body)
        for k in ("@graph", "mainEntity", "mainEntityOfPage", "hasPart"):
            if isinstance(node.get(k), (list, dict)):
                _ld_bodies(node[k], out)


def structured_text(html: str) -> tuple[str, str]:
    """(text, kind) a script-built page carries without running its script.

    kind "structured_data": the longest schema.org articleBody in the page's
    JSON-LD (inside @graph too), which news and blog pages ship for search
    engines whatever the body looks like. kind "description": the longest of
    the page's own og/meta descriptions, a summary rather than the page, and
    named as such by every caller. ("", "") when the page carries neither.
    trafilatura reads the JSON-LD itself when it is installed; this is the
    stdlib path, and the one web_fetch's default page text uses."""
    import json
    from html import unescape
    body = str(html or "")
    found: list = []
    for raw in _LD.findall(body):
        try:
            _ld_bodies(json.loads(raw.strip(), strict=False), found)
        except ValueError:
            continue
    if found:
        best = max(found, key=len)
        best = unescape(re.sub(r"<[^>]+>", " ", best))
        return _tidy(best), "structured_data"
    descs = []
    for tag in _META.findall(body):
        name = re.search(r"(?i)\b(?:property|name)=[\"']([^\"']+)", tag)
        val = re.search(r"(?is)\bcontent=(\"[^\"]*\"|'[^']*')", tag)
        if name and val and name.group(1).lower() in _DESC_NAMES:
            descs.append(unescape(val.group(1)[1:-1]).strip())
    if descs:
        return " ".join(max(descs, key=len).split()), "description"
    return "", ""


def _tidy(text: str) -> str:
    """Line structure kept, runs of blank lines collapsed."""
    out, blank = [], 0
    for ln in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        ln = " ".join(ln.split())
        if not ln:
            blank += 1
            if blank > 1 or not out:
                continue
        else:
            blank = 0
        out.append(ln)
    return "\n".join(out).strip()


# ------------------------------------------- readability port (stdlib)
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
         "link", "meta", "param", "source", "track", "wbr"}
_SKIP = {"script", "style", "noscript", "template", "iframe", "svg",
         "canvas", "form", "button", "select", "option", "textarea", "head"}
_DROP = {"nav", "footer", "aside", "menu"}
_BLOCK = {"p", "div", "article", "section", "td", "pre", "blockquote",
          "li", "main", "figure", "figcaption", "dd", "dt"}
# class/id words that mark chrome. A node carrying one of these is dropped
# unless it also carries a content word, which is the readability rule that
# keeps "article-header" and drops "site-header".
_NEG = re.compile(r"(?i)(?:^|[-_ ])(nav|navbar|menu|footer|sidebar|comment|"
                  r"share|social|promo|banner|cookie|consent|newsletter|"
                  r"subscribe|related|advert|ads?|breadcrumb|pagination|"
                  r"popup|modal|masthead|toolbar|skip|paywall|signup|"
                  r"login|widget|disqus|outbrain|taboola)(?:$|[-_ ])")
_POS = re.compile(r"(?i)(article|body|content|entry|hentry|main|page|post|"
                  r"text|blog|story|read)")
_MIN_CANDIDATE = 25      # a block shorter than this is not a paragraph


class _Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs, children, parent):
        self.tag, self.attrs = tag, attrs
        self.children, self.parent = children, parent

    def classes(self) -> str:
        a = self.attrs or {}
        return f"{a.get('class', '')} {a.get('id', '')}".strip()

    def text(self) -> str:
        return _node_text(self)


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root", {}, [], None)
        self.stack = [self.root]
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _SKIP:
            self.skip += 1
        node = _Node(tag, dict(attrs or []), [], self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self.skip or not data.strip():
            return
        self.stack[-1].children.append(data)


def _node_text(node) -> str:
    """The node's text with one line per block, the shape a reader sees."""
    if isinstance(node, str):
        return " ".join(node.split())
    parts = []
    for c in node.children:
        if isinstance(c, str):
            parts.append(" ".join(c.split()))
        else:
            inner = _node_text(c)
            if not inner:
                continue
            if c.tag in _BLOCK or c.tag in ("h1", "h2", "h3", "h4", "h5",
                                            "h6", "br", "tr", "table"):
                parts.append("\n" + inner + "\n")
            else:
                parts.append(inner)
    return re.sub(r"[ \t]+", " ", "".join(parts))


def _link_chars(node) -> int:
    if isinstance(node, str):
        return 0
    if node.tag == "a":
        return len(node.text())
    return sum(_link_chars(c) for c in node.children)


def _prune(node) -> None:
    keep = []
    for c in node.children:
        if isinstance(c, str):
            keep.append(c)
            continue
        if c.tag in _DROP:
            continue
        cls = c.classes()
        if cls and _NEG.search(cls) and not _POS.search(cls):
            continue
        _prune(c)
        keep.append(c)
    node.children = keep


def _walk(node):
    if isinstance(node, str):
        return
    yield node
    for c in node.children:
        yield from _walk(c)


def _block_score(node) -> float:
    text = node.text()
    if len(text) < _MIN_CANDIDATE:
        return 0.0
    score = 1.0 + text.count(",") + text.count("\u3002")
    score += min(len(text) / 100.0, 3.0)
    links = _link_chars(node)
    if links and text:
        score *= max(0.0, 1.0 - min(links / len(text), 1.0))
    return score


def _readability_text(html: str) -> str:
    """The best-scoring container and its qualifying siblings, as text.
    '' when the page has no readable container, so the caller can fall back
    rather than quote a navigation menu as an article."""
    tree = _Tree()
    try:
        tree.feed(str(html or ""))
        tree.close()
    except Exception:                                       # noqa: BLE001
        return ""
    root = tree.root
    _prune(root)
    scores: dict[int, float] = {}
    nodes: dict[int, _Node] = {}
    for node in _walk(root):
        if node.tag not in _BLOCK:
            continue
        s = _block_score(node)
        if not s:
            continue
        for target, weight in ((node.parent, 1.0),
                               (getattr(node.parent, "parent", None), 0.5)):
            if target is None:
                continue
            scores[id(target)] = scores.get(id(target), 0.0) + s * weight
            nodes[id(target)] = target
    if not scores:
        return ""
    best_id = max(scores, key=lambda k: scores[k])
    best = nodes[best_id]
    top = scores[best_id]
    chunks = [best.text()]
    parent = best.parent
    if parent is not None:
        floor = max(10.0, top * 0.2)
        for sib in parent.children:
            if isinstance(sib, str) or sib is best:
                continue
            if scores.get(id(sib), 0.0) >= floor:
                chunks.append(sib.text())
    return _tidy("\n\n".join(chunks))


# ------------------------------------------------------------- passages
_STOP = frozenset("""a an and are as at be but by for from had has have how
i if in into is it its me my no not of on or our so than that the their
them then there these they this to was we were what when where which who
why will with you your about does do did can could should would vs versus
tell give show find""".split())


def terms(text: str) -> list[str]:
    """The content words a question is asking about."""
    out = []
    for w in re.findall(r"[a-z0-9][a-z0-9+._-]{1,}", str(text or "").lower()):
        if w in _STOP or len(w) < 3:
            continue
        out.append(w)
    return out


def passages(text: str, question: str, *, budget: int = 3000,
             max_n: int = 6) -> list[dict]:
    """The parts of a page that answer the question, each with where it
    sits in the page.

    Every excerpt is a contiguous slice of the page's own text, so a reader
    can find it again in the source. Ranking is term overlap weighted by how
    rare a term is on this page (a word the page repeats everywhere
    separates nothing). When nothing matches, the page's opening block is
    kept: it is still text that page printed, and a reader wants the lede
    even when the wording differs.
    """
    blocks = _blocks(text)
    if not blocks:
        return []
    want = set(terms(question))
    n = len(blocks)
    df: dict[str, int] = {}
    for b in blocks:
        for w in set(terms(b)):
            df[w] = df.get(w, 0) + 1
    scored = []
    for i, b in enumerate(blocks):
        hits = 0.0
        for w in terms(b):
            if w in want:
                hits += 1.0 + (n / max(1, df.get(w, 1))) / 10.0
        scored.append((hits, i, b))
    picked = [s for s in scored if s[0] > 0]
    picked.sort(key=lambda s: (-s[0], s[1]))
    chosen = sorted(picked[:max_n], key=lambda s: s[1])
    if not chosen:
        chosen = [(0.0, 0, blocks[0])]
    out, used = [], 0
    per = max(300, budget // max(1, len(chosen)))
    for score, i, b in chosen:
        if used >= budget:
            break
        cut = b[:max(0, min(per, budget - used))]
        out.append({"text": cut, "start": i, "score": round(score, 2)})
        used += len(cut)
    return out


def _blocks(text: str) -> list[str]:
    """Paragraph-sized pieces: blank lines separate, and consecutive short
    lines (a list, a table) stay together so a row is never split."""
    raw = [ln.strip() for ln in str(text or "").split("\n")]
    blocks, cur = [], []
    for ln in raw:
        if not ln:
            if cur:
                blocks.append(" ".join(cur))
                cur = []
            continue
        if len(ln) < 60 and cur and len(cur[-1]) < 60:
            cur.append(ln)
            continue
        if cur:
            blocks.append(" ".join(cur))
        cur = [ln]
    if cur:
        blocks.append(" ".join(cur))
    return [b for b in blocks if len(b) >= 20]
