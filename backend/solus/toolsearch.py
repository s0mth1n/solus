"""Search over the tools this build has, for the ones a turn was not offered.

PORTED FROM A PEER (row 61, main 12-17; the owner's rule is port rather than
write). Source: NousResearch/hermes-agent, tools/tool_search_catalog.py (495
lines) at HEAD. Ported whole and unaltered in behaviour: the field weights
(description 1, search hint 2, name 3), the coverage tiers (0.34 partial, 0.60
strong), the short-query rule at three terms, the IDF term weighting, the
action groups that keep "list" from matching a create tool, the stop list, the
Snowball stemming, and the listing line that is a tool's first sentence clipped
to 80 characters.

NOT PORTED, and each for the same reason - there is nothing here for it to do:
  their tools/deferral.py (1,075 lines), the three bridge tools that replace
    deferrable tools in the model-visible array. This tree does not defer; the
    search below is additive.
  their service anchoring and connector search (Service, _anchors,
    connections_in_scope): we have no MCP services and no connectors.
  their `loaded` set: our turns carry one tool list, not a visible/deferred
    split, so there is no "already loaded" to answer with.

WHY THE SEARCH HALF AND NOT THE BRIDGE: the bridge changes what a turn CAN do,
and the search only changes what it can SEE. A wrong index behind the bridge
removes a capability; behind an additive search it costs one call and changes
nothing. That is also the answer to "what happens when a search finds nothing":
nothing at all - the turn keeps the tools it had, and the tool says so with the
size of what it searched.
"""
import functools
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field

TEXT_WEIGHT, HINT_WEIGHT, NAME_WEIGHT = 1, 2, 3
PARTIAL_COVERAGE, STRONG_COVERAGE = 0.34, 0.60
SHORT_QUERY_TERMS = 3
CATALOG_SUMMARY_MAX_CHARS = 80

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_SENTENCE_END_RE = re.compile(r"(?<!\be\.g)(?<!\bi\.e)(?<!\betc)[.!?](?=\s|$)")
_thread_local = threading.local()


@functools.lru_cache(maxsize=16384)
def _stem(token: str) -> str:
    """Stem one token, memoized. Snowball stemmers carry mutable parsing state
    and a search can run on parallel threads, so the stemmer is one per thread,
    created on first use - which is also what keeps its import cost off a turn
    that never searches."""
    if getattr(_thread_local, "stemmer", None) is None:
        import snowballstemmer          # lazily: a turn that never searches
        _thread_local.stemmer = snowballstemmer.stemmer("english")
    return _thread_local.stemmer.stemWord(token)


def _words(text: str) -> list:
    return _TOKEN_RE.findall(_CAMEL.sub(" ", text).lower())


def _tokenize(text: str) -> list:
    return [_stem(w) for w in _words(text)] if text else []


_STOP = set("a an the my our your this that these those to of for in on at "
            "with from by and or me i it is are be please can how what which "
            "into about some via using use need want do does mcp tool "
            "tools".split())
# THE ACTION GROUPS ARE BUILT ON FIRST SEARCH, NOT AT IMPORT (main 12-17).
# Building them stems words, and stemming imports snowballstemmer, which costs
# 0.067 s measured on this box. A turn that never searches should not pay it,
# and every turn imports this module.
_ACTIONS_CACHE = None
_ACTION_WORDS = (
    "list show enumerate browse",
    "get fetch read retrieve view open info details",
    "find search query lookup",
    "create add new make insert generate compose",
    "update edit modify change patch rename",
    "delete remove trash", "send post deliver", "run execute exec invoke",
    "download pull export save", "upload push import attach",
    "publish host deploy share",
)


def _actions() -> dict:
    global _ACTIONS_CACHE
    if _ACTIONS_CACHE is None:
        _ACTIONS_CACHE = {word: group for words in _ACTION_WORDS
                          for group in [frozenset(_tokenize(words))]
                          for word in group}
    return _ACTIONS_CACHE


def _first_sentence(description: str) -> str:
    text = " ".join((description or "").split())
    m = _SENTENCE_END_RE.search(text)
    return text[:m.end()] if m else text


def _short_desc(description: str) -> str:
    text = _first_sentence(description)
    if len(text) <= CATALOG_SUMMARY_MAX_CHARS:
        return text
    cut = text[:CATALOG_SUMMARY_MAX_CHARS].rsplit(" ", 1)[0]
    return (cut or text[:CATALOG_SUMMARY_MAX_CHARS]) + "..."


@dataclass
class CatalogEntry:
    name: str
    description: str
    schema: dict
    source_name: str = ""
    search_hint: str = ""
    fields: dict = field(init=False, repr=False)
    actions: set = field(init=False, repr=False)

    def __post_init__(self):
        text = _entry_search_text(self.schema, self.source_name)
        self.fields = dict.fromkeys(_tokenize(text), TEXT_WEIGHT)
        self.fields.update(dict.fromkeys(_tokenize(self.search_hint),
                                         HINT_WEIGHT))
        self.fields.update(dict.fromkeys(
            _tokenize(self.name.rsplit("__", 1)[-1]), NAME_WEIGHT))
        actions = _actions()
        self.actions = {t for t, w in self.fields.items()
                        if w > TEXT_WEIGHT and t in actions}


def _entry_search_text(td: dict, source_label: str = "") -> str:
    """Name words, the group label, the description and the top-level
    parameter names. A schema body is noise with no recall gain, and the group
    label lets a query naming a group reach a tool whose name omits it."""
    fn = td.get("function") or {}
    name = str(fn.get("name") or "")
    name_words = re.sub(r"[_.:-]", " ", name)
    extra = (source_label if source_label
             and source_label not in name_words.split() else "")
    params = fn.get("parameters")
    props = params.get("properties") if isinstance(params, dict) else None
    param_names = " ".join(props) if isinstance(props, dict) else ""
    return (f"{name_words} {extra} {fn.get('description') or ''} "
            f"{param_names}")


def build_catalog(tool_defs, group_of=None, hints=None) -> list:
    """One entry per tool, in the order the defs arrive. group_of(name) names
    the group a tool belongs to, which is what a caller needs to switch it on."""
    out = []
    for td in tool_defs or []:
        fn = td.get("function") or {}
        name = str(fn.get("name") or "")
        if not name:
            continue
        group = ""
        if group_of is not None:
            try:
                group = str(group_of(name) or "")
            except Exception:          # noqa: BLE001 - a label is not worth a failure
                group = ""
        hint = ""
        if hints:
            hint = str(hints.get(name) or "")
        out.append(CatalogEntry(name, fn.get("description") or "", td,
                                source_name=group, search_hint=hint))
    return out


@dataclass(frozen=True)
class _Term:
    word: str
    stem: str
    alternatives: frozenset
    weight: float
    known: bool


@dataclass(frozen=True)
class Match:
    entry: CatalogEntry
    tier: str = "strong"
    missing: tuple = ()
    coverage: float = 1.0
    relevance: float = 0.0


def _corpus_stats(catalog) -> Counter:
    return Counter(t for entry in catalog for t in entry.fields)


def _terms(words, frequencies: Counter, size: int) -> list:
    terms = {}
    for word in sorted(words - _STOP):
        stem = _stem(word)
        options = _actions().get(stem, frozenset({stem}))
        count = max(frequencies[t] for t in options)
        weight = (max(0.25, math.log((size + 1) / (count + 0.5))
                      / math.log((size + 1) / 1.5))
                  if count and size > 1 else 1.0)
        terms.setdefault(options, _Term(word, stem, options, weight,
                                       bool(count)))
    return list(terms.values())


def _score(entry: CatalogEntry, terms, anchored: bool = False):
    score = relevance = 0.0
    missing = []
    content = False
    hint_matches = 0
    for term in terms:
        weight = max(entry.fields.get(t, 0) for t in term.alternatives)
        if not weight or (term.stem in _actions() and weight == TEXT_WEIGHT
                          and entry.actions
                          and term.alternatives.isdisjoint(entry.actions)):
            missing.append(term.word)
            continue
        content |= term.stem not in _actions()
        hint_matches += entry.fields.get(term.stem) == HINT_WEIGHT
        score += term.weight
        relevance += term.weight * weight * (
            1 if term.stem in entry.fields else 0.7)
    coverage = score / sum(t.weight for t in terms) if terms else 1.0
    if (coverage < PARTIAL_COVERAGE
            or (not content and any(t.stem not in _actions()
                                    for t in terms))):
        return None
    strong = coverage >= STRONG_COVERAGE and all(t.known for t in terms)
    if hint_matches >= 2 and len(missing) == 1 and content:
        strong = True
    if any(_stem(word) in _actions() for word in missing):
        strong = False
    return Match(entry, "strong" if strong else "partial", tuple(missing),
                 coverage, relevance)


def rank(catalog, query: str, stats: Counter = None) -> list:
    """Every entry the query reaches, best first: strong tiers before partial,
    then coverage, then relevance, then the shorter name."""
    words = set(_words(query))
    terms = _terms(words, stats or _corpus_stats(catalog), len(catalog))
    if not terms:
        return []
    hits = [h for entry in catalog if (h := _score(entry, terms))]
    return sorted(hits, key=lambda h: (h.tier != "strong", -h.coverage,
                                       -h.relevance, len(h.entry.name),
                                       h.entry.name))


def search(catalog, query: str, limit: int = 5, stats: Counter = None) -> list:
    """The matches worth naming: the strong tier when there is one, otherwise
    the best coverage there is, but only for a short query whose every term the
    corpus knows - the rule their search_catalog uses."""
    if limit <= 0:
        return []
    hits = rank(catalog, query, stats=stats)
    strong = [h for h in hits if h.tier == "strong"]
    if strong:
        return [h.entry for h in strong][:limit]
    tokens = set(_tokenize(query))
    stats = stats or _corpus_stats(catalog)
    if not hits or not tokens <= stats.keys() or len(tokens) > SHORT_QUERY_TERMS:
        return []
    top = hits[0].coverage
    return [h.entry for h in hits if h.coverage == top][:limit]


def _exact(catalog, query: str):
    """A tool whose name (or name tail) is exactly what was asked for."""
    wanted = query.strip().lower()
    tails = []
    for entry in catalog:
        if entry.name.lower() == wanted:
            return entry
        if entry.name.rsplit("__", 1)[-1].lower() == wanted:
            tails.append(entry)
    return tails[0] if len(tails) == 1 else None


def resolve(catalog, query: str, limit: int = 5) -> dict:
    """The answer a caller wants, ported from their resolve_search minus the
    service and connector branches: an exact name wins, then the strong tier,
    then the closest partial matches with the words that did not match named,
    and "none" with the words that reached nothing.

    THE PARTIAL BRANCH IS WHY THIS EXISTS (main 12-17): search() is their
    search_catalog, which answers only a short query whose every term the
    corpus knows. A long natural sentence - "send a message to someone on
    WhatsApp" - has no strong hit and more than three terms, so search() says
    nothing, while their dispatcher answers it with partial matches and the
    unmatched words. This is that branch.
    """
    exact = _exact(catalog, query)
    if exact is not None:
        return {"outcome": "found", "entries": [exact], "unmatched": ()}
    words = set(_words(query))
    hits = rank(catalog, query)
    strong = [h for h in hits if h.tier == "strong"]
    if strong:
        return {"outcome": "found",
                "entries": [h.entry for h in strong][:limit],
                "unmatched": ()}
    partial = [h for h in hits if h.tier == "partial"][:3]
    if partial:
        return {"outcome": "partial",
                "entries": [h.entry for h in partial][:limit],
                "unmatched": partial[0].missing}
    return {"outcome": "none", "entries": [],
            "unmatched": tuple(sorted(words - _STOP))}
