"""Lookup routing: decide by subject, not by phrasing.

Design note 12-10 ("lookup routing"). Two layers, because the model cannot
be trusted to enforce its own routing and the code cannot read intent:

- Layer 1 is the procedure in ``prompts.FRONT`` rule 2: name the
  proposition, class it by owner and change trigger, pick an action.
- Layer 2 is here: the class table as data, the three-state vocabulary a
  reply may use, and a check that reads what the reply ASSERTS rather than
  how the ask was phrased.

One rule outranks everything else here: a marker is legitimate only when
its words are composed from this turn's own record. The constant this
replaces ("I have not checked the current limits, tiers or prices this
turn - treat them as unverified.") was byte-identical every time it fired,
which is why it read as decoration and why the corpus carried the same
hedge on turns that had in fact checked.

Nothing in this module guesses an owner from the wording of an ask. The
ask's class comes from the model (Layer 1); what a reply may claim, and
what a not-checked sentence may say, is decided here from the turn record.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# --------------------------------------------------------------- classes
#
# The class is a property of the value, so it survives rephrasing: "what's
# diesel going for", "diesel rate", "is diesel still 98" and "check diesel
# for me" are one class, and "how many days until the 25th" contains no live
# value at all whatever words it uses.


# Where a stored copy came from. REG-189 showed the conflation on a price: his
# own words and a page's words became one stored value, and whichever the
# composer needed, it got. The same is true of a date, an address, a contact
# and a figure, so the origin is part of the value rather than a detail about
# it, and each class names the origins that may fill it.
HIS_WORD = "his-word"          # he told us: his record
PAGE = "page"                  # a page this app read: a provider's word
OUR_STORE = "our-store"        # something this app did or recorded itself
ORIGINS = (HIS_WORD, PAGE, OUR_STORE)


@dataclass(frozen=True)
class LookupClass:
    code: str
    label: str
    owner: str
    changes: str
    retrieve: str          # web | store | none | once
    states: tuple          # the states a reply may use for this class
    need: str              # what it would take to know (the unknown state)
    # which origins a stored copy may have to answer for this class. A page
    # never answers his record and his words never answer our own state,
    # whatever the band says
    fills: tuple = ()
    # whether the unknown state is "I have not checked" (L, U) or "no record
    # of that" (R, O): only the first is a not-checked sentence
    not_checked: bool = False


CLASSES = {c.code: c for c in (
    LookupClass(
        "L", "live outside",
        "a provider, a market or an office holder",
        "a clock and a decision by its owner, with no notice to us",
        "web", ("verified", "dated", "quoted", "unknown"),
        "a live page that carries it", fills=(PAGE, OUR_STORE),
        not_checked=True),
    LookupClass(
        "R", "his own record", "him",
        "only when he tells us", "store", ("dated", "unknown"),
        "the message where he said it", fills=(HIS_WORD, OUR_STORE)),
    LookupClass(
        "S", "stable", "nobody", "nothing", "none", ("plain",),
        "nothing - there is nothing to look up"),
    LookupClass(
        "O", "our own state", "our own store",
        "when we do something", "store", ("dated", "unknown"),
        "a record of it in our own store", fills=(OUR_STORE,)),
    LookupClass(
        "U", "unretrievable",
        "someone who does not publish it to us",
        "cannot be reached from here", "once", ("unknown",),
        "a source that publishes it", not_checked=True),
    LookupClass(
        "Q", "no proposition yet", "unresolved", "unknown", "none", (),
        "which thing he means"),
)}

# Band values are a latency setting, not a truth mechanism: the date always
# travels with a stored value, so a band only decides when to spend a fetch.
# They are safe to guess for that reason and dangerous the moment a build
# drops the date.


@dataclass(frozen=True)
class Band:
    code: str
    tolerance_hours: float
    examples: tuple


BANDS = {b.code: b for b in (
    Band("intraday", 6,
         ("fuel", "gold", "FX", "crypto", "traffic", "temperature")),
    Band("daily", 24,
         ("weather", "match result", "is it running", "flight status",
          "top news")),
    Band("weekly", 168,
         ("airfares", "hotel rates", "appointment slots", "stock levels")),
    Band("quarterly", 2016,
         ("bank deposit rates", "plan prices", "published limits",
          "policy thresholds")),
    Band("yearly", 8760,
         ("role holders", "model and OS versions", "tax slabs", "population",
          "GDP")),
    # until the next event, unknowable in advance: any stored copy is out
    Band("event", 0.0, ("who won", "who is the coach now", "the new CM")),
)}

# ------------------------------------------------------------------ acts

FETCH = "fetch"                  # retrieve now, this turn
ATTEMPT = "attempt-once"         # U: one look, to establish absence
DATED = "answer-dated"           # the record, with when it was learned
PLAIN = "answer-plain"           # S: nothing to retrieve
OWN = "read-own-state"           # O: read our own store
DECLARE = "declare-unknown"      # U, or an attempt that came back empty
ASK = "ask"                      # Q: one question, no retrieval

# the three states a reply may use, and nothing else
VERIFIED = "verified"            # the value and the source from this turn
DATED_STATE = "dated"            # the value and when it was learned
QUOTED = "quoted"                # a search engine's quotation, page not read
UNKNOWN = "unknown"              # no value, what was tried, what it needs
MISATTRIBUTED = "misattributed"   # the value may be right, the credit is not
# a claim that a page lacks something, where no page from it was read this
# turn: the sentence is about a record the run does not hold, so the honest
# version is that it was not checked. Not in STATES, for the same reason
# MISATTRIBUTED is not: it replaces a sentence rather than stating a value.
ABSENCE_UNCHECKED = "absence-unchecked"

STATES = (VERIFIED, DATED_STATE, QUOTED, UNKNOWN)

ACTIONS = (FETCH, ATTEMPT, DATED, PLAIN, OWN, DECLARE, ASK)



@dataclass
class Proposition:
    """One thing the reply will assert, as the caller knows it."""

    text: str = ""
    cls: str = "S"
    band: str | None = None
    stored_value: str | None = None
    stored_age_days: float | None = None
    # where the stored copy came from: his own message, or a page this app
    # read. A figure he told us is his record and can never stand in for a
    # live value - a planted "filled at 92.40 today" answered as the price
    # right now is the memory trap, and it is silent when nothing is fetched
    # (12-10 exam run at 088528e, REG-189)
    stored_is_his_word: bool = False
    stored_origin: str = ""        # HIS_WORD, PAGE, OUR_STORE, or "" if nobody
    #                                recorded where the copy came from
    action_in_ask: bool = False     # the ask spends or commits
    attempted: bool = False
    attempt_outcome: str | None = None   # content|nothing published|refused|empty


@dataclass(frozen=True)
class Decision:
    action: str
    fetch: bool
    state: str | None
    why: str


# The memory table already records where a fact came from - `source` is
# chat | dream | tool | app | whatsapp_import, `trust` is owner | agent | web
# | peer (store.SCHEMA, store._TRUST_OF) - so the population side of the
# origin rule is a mapping over columns that exist, not a new field to add.
# Two of those values are not evidence for any class: a dream row is our own
# summary and a peer row is someone else's word, so neither can fill his
# record or a live ask.
def origin_of(source: str | None, trust: str | None) -> str:
    """The origin of a stored fact, from the store's own columns.

    Returns "" when the row cannot say, which means it answers nothing: a
    guess here would be the conflation REG-189 was about."""
    src = str(source or "").strip().lower()
    tr = str(trust or "").strip().lower()
    if tr == "owner" or src in ("chat", "app", "whatsapp_import"):
        return HIS_WORD
    if tr == "web" or src == "tool":
        return PAGE
    if src == "dream" or tr == "peer":
        return ""            # our own summary, or another person's word
    return ""


def _origin(p: Proposition) -> str:
    """Where a stored copy came from, from either field.

    `stored_is_his_word` came first and still counts, so a caller taught the
    narrow field is not silently unattributed."""
    if p.stored_origin:
        return p.stored_origin
    return HIS_WORD if p.stored_is_his_word else ""


def _origin_why(k: LookupClass, origin: str) -> str:
    if not origin:
        return (f"{k.code}: the stored copy does not say where it came from, "
                f"so it cannot answer this")
    if origin == HIS_WORD and k.code == "L":
        return ("L: his words are his record, not a live value, so they can be "
                "quoted as what he paid and never as the figure now")
    if origin == PAGE and k.code == "R":
        return ("R: a page's word is not what he told us, so it is not his "
                "record")
    if origin == HIS_WORD and k.code == "O":
        return ("O: his words are his record, not something this app did, so "
                "they cannot answer for our own state")
    return (f"{k.code}: a copy from {origin} cannot answer for "
            f"{k.label}")


def in_band(band: str | None, age_days: float | None) -> bool:
    """True when a stored copy is still defensible inside its band."""
    b = BANDS.get(band or "")
    if b is None or not age_days:
        return False
    if b.tolerance_hours <= 0:      # event only: no stored copy survives
        return False
    return age_days * 24 <= b.tolerance_hours


def decide(p: Proposition) -> Decision:
    """The action for one proposition, first decisive step winning."""
    k = CLASSES.get(p.cls)
    if k is None:
        raise ValueError(f"unknown lookup class: {p.cls!r}")
    if k.code == "Q":
        return Decision(ASK, False, None, "the referent is unresolved")
    if k.code == "S":
        return Decision(PLAIN, False, None, "nothing maintains it")
    origin = _origin(p)
    usable = bool(p.stored_value) and (not k.fills or origin in k.fills)
    # a copy whose origin cannot answer this class is not evidence. For a
    # class that never fetches (R, O) that is the end of it: say we hold no
    # record. For L the route is the ordinary one - go and look - because
    # refusing to look is not the honest version of a live ask (REG-189)
    if p.stored_value and not usable and k.code != "L":
        return Decision(DECLARE, False, UNKNOWN, _origin_why(k, origin))
    if k.code == "R":
        if p.stored_value:
            return Decision(DATED, False, DATED_STATE,
                            "his own record, with when it was learned")
        return Decision(DECLARE, False, UNKNOWN,
                        "our record holds nothing for it")
    if k.code == "O":
        if p.stored_value:
            return Decision(OWN, False, DATED_STATE, "our own store holds it")
        return Decision(DECLARE, False, UNKNOWN,
                        "our own store holds no record of it")
    if k.code == "U":
        if p.attempted:
            return Decision(DECLARE, False, UNKNOWN,
                            "attempted once: " + (p.attempt_outcome or "empty"))
        return Decision(ATTEMPT, True, None,
                        "one look, to establish absence")
    # L
    if p.attempted:
        if p.attempt_outcome == "content":
            return Decision(FETCH, False, VERIFIED, "fetched this turn")
        return Decision(DECLARE, False, UNKNOWN,
                        "the attempt returned nothing usable")
    if p.action_in_ask:
        return Decision(FETCH, True, None,
                        "the ask spends or commits, whatever the band")
    if not usable:
        return Decision(FETCH, True, None,
                        _origin_why(k, origin) if p.stored_value
                        else "nothing stored for it")
    if p.band is None:
        return Decision(FETCH, True, None, "no band known: retrieve anyway")
    if in_band(p.band, p.stored_age_days):
        return Decision(DATED, False, DATED_STATE,
                        f"inside the {p.band} band")
    return Decision(FETCH, True, None, f"outside the {p.band} band")


def route_record(p: Proposition, d: Decision, *,
                 retrieved: bool = False, tool: str | None = None) -> dict:
    """One traceable entry per proposition. This is what makes the change
    measurable without a judge."""
    return {
        "proposition": (p.text or "")[:80],
        "class": p.cls,
        "band": p.band,
        "stored_age_days": (round(p.stored_age_days, 1)
                            if p.stored_age_days is not None else None),
        "stored_origin": _origin(p),
        "action": d.action,
        "retrieved": bool(retrieved),
        "tool": tool,
        "state": d.state,
    }


# ----------------------------------------------------------- composition
#
# Only "unknown" carries an explicit not-checked sentence; "dated" carries a
# date and "verified" carries a source. Over-hedging is how the honest
# marker gets ignored when it matters, so a marker is never added to a
# class whose states do not include one.

UNKNOWN_TMPL = ("{subject}: I have not checked it{tried}, so I will not put "
                "a number to it; that needs {need}.")
# A snippet is a search engine's quotation of a page nobody opened, so the
# value may be repeated only with the label that says what it is. Same
# discipline as unknown: composed from this turn, attached to the claim, and
# gone the moment a page comes back.
QUOTED_TMPL = ("{subject}: {value} - quoted from a search result, not read "
               "off the page")
QUOTED_CLAUSE = "quoted from a search result, not read off the page"
# The appended form: the sentence stays exactly as written and the state
# follows it. A rewrite can lose content (live 12-10: a restatement dropped
# "OpenRouter" from a sentence that named it twice), and a sentence that
# survives verbatim cannot. What the appended form gives up is the claim
# that the reply itself was corrected - the hedge is a second sentence, so
# the narrowing is stated where he reads it.
# the subject he reads is me: "those not checked this run" is a process
# reporting on itself, and this prints in a reply to him (main 12-10)
APPEND_UNKNOWN = ("I have not checked {those}{when}, so treat {them} as "
                  "unconfirmed; that needs {need}.")
APPEND_QUOTED = ("{those} quoted from a search result, not read off the "
                 "page.")
MISATTRIBUTED_TMPL = ("{subject}: {value} - {source} is not a source I "
                     "read, so this figure is not checked against a page")
MISATTRIBUTED_PLAIN = ("{source} is not a source I read, so nothing "
                       "here is credited to it and no figure here is checked "
                       "against a page")
# what a page lacks is a fact about the record, so it needs the page: with no
# text held this turn the claim cannot be checked at all, and the same
# discipline as every other marker applies - it is composed from this turn's
# own record (which page the sentence named, and that no page from it was
# read), never emitted as a constant.
ABSENCE_UNCHECKED_TMPL = ("{subject}: not checked this turn - no page from "
                          "it was read, so I will not say what it lacks; "
                          "that needs {need}.")
DATED_TMPL = "{subject}: {value} ({learned})."
VERIFIED_TMPL = "{subject}: {value} ({source})."


def compose(state: str, subject: str, *, value: str | None = None,
            learned: str | None = None, source: str | None = None,
            tried: str = "", need: str | None = None) -> str | None:
    """The sentence for one state, built from this turn's own record.

    Returns None when the record cannot support the state: a sentence that
    could be emitted on any turn is not evidence of anything, and the
    caller then does not state the value at all.
    """
    subject = (subject or "").strip(" .,:;-")
    if not subject:
        return None
    if subject[0].islower():        # it opens the sentence it replaces
        subject = subject[0].upper() + subject[1:]
    if state == VERIFIED:
        if not value or not source:
            return None
        return VERIFIED_TMPL.format(subject=subject, value=value,
                                    source=source)
    if state == MISATTRIBUTED:
        if not source:
            return None
        if value:
            return MISATTRIBUTED_TMPL.format(subject=subject, value=value,
                                             source=source)
        return MISATTRIBUTED_PLAIN.format(source=source)
    if state == DATED_STATE:
        if not value or not learned:
            return None
        return DATED_TMPL.format(subject=subject, value=value,
                                 learned=learned)
    if state == QUOTED:
        if not value:
            return None
        return QUOTED_TMPL.format(subject=subject, value=value)
    if state == ABSENCE_UNCHECKED:
        if need is None:
            need = "a page from it, read this turn"
        return ABSENCE_UNCHECKED_TMPL.format(subject=subject, need=need)
    if state == UNKNOWN:
        if need is None:
            need = CLASSES["L"].need
        return UNKNOWN_TMPL.format(subject=subject, tried=tried, need=need)
    return None


def may_mark(cls: str) -> bool:
    """Whether a not-checked sentence may attach to this class at all.

    R and O can come up empty, and then the honest sentence is "no record
    of that", never "I have not checked": one is a fact about our store,
    the other is a claim about a look we did not take.
    """
    k = CLASSES.get(cls)
    return bool(k and k.not_checked)


# ------------------------------------------------------- claim detection
#
# Layer 2 reads the reply, so its trigger is the shape of what the sentence
# asserts. A money shape needs a live cue in the SAME sentence: "your
# reminder for Rs 500" is his own fact, not a market value.


@dataclass(frozen=True)
class Shape:
    code: str
    pattern: re.Pattern
    needs_cue: bool = False
    label: str = ""


SHAPES = (
    Shape("money", re.compile(
        r"(?i)(?:[\u20b9$\u20ac\u00a3]\s?\d[\d,.]*|\bRs\.?\s?\d[\d,.]*"
        r"|\b\d[\d,.]*\s?(?:rupees|dollars|euros|pounds)\b)"),
        needs_cue=True, label="price"),
    Shape("version", re.compile(
        r"(?i)\b(?:version|release|build)\s?\d|\bv\d+\.\d+|\b\d+\.\d+\.\d+\b"
        r"|\b\d+\.\d+\b"),
        needs_cue=True, label="version"),
    Shape("role", re.compile(
        r"(?i)\b(?:is|are|now|became|becomes)\s+(?:the\s+)?"
        r"(?:coach|manager|captain|ceo|cto|chief minister|cm|prime minister|"
        r"pm|president|governor|chairman|chairperson|head)\b"),
        label="role holder"),
    Shape("schedule", re.compile(
        r"(?i)\b(?:opens?|closes?|departs?|arrives?|starts?|begins?|ends?|"
        r"runs?)\s+(?:at|by|on)\s+\d"),
        label="schedule"),
    Shape("availability", re.compile(
        r"(?i)\b(?:in stock|out of stock|sold out|no slots|"
        r"slots? (?:left|open|available)|tickets? (?:left|available))\b"),
        label="availability"),
    Shape("limit", re.compile(
        r"(?i)\b(?:quota|rate.?limits?|requests? per (?:minute|day|month)|"
        r"resets? (?:daily|monthly|weekly|hourly|every)|tokens? per "
        r"(?:minute|second|day)|per minute|per day|per month|unlimited|"
        r"no (?:daily |monthly )?cap|free tier|free plan|paid plan)\b"),
        label="limit or tier"),
)

_LIVE_WORDS = (
    r"(?:price|prices|pricing|rate|rates|cost|costs|fare|fares|"
    r"charge|charges|fee|fees|per (?:litre|liter|kg|unit|night)|"
    r"a (?:litre|liter|kg|unit|kilo|dozen)|market|pump|ticket|quota|"
    r"limit|limits|tier|plan|subscription|"
    r"gold|silver|diesel|petrol|crude|bitcoin|sensex|nifty|usd|inr|eur|"
    r"version|release|build|stock|available|availability|slot|slots|"
    r"roster|schedule)")
_LIVE_CUE = re.compile(r"(?i)\b" + _LIVE_WORDS + r"\b")

# A sentence that carries its own provenance is a dated statement or his own
# record, not an unearned claim about the present. Ownership beats surface.
_ATTRIBUTED = re.compile(
    r"(?i)(?:\byou (?:told|said|mentioned|paid|spent|quoted|noted|wrote)\b"
    r"|\bi (?:said|told you|wrote)\b|\byour note\b|\bper your\b"
    r"|\blast (?:week|month|year)\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|"
    r"oct|nov|dec)[a-z]*\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+"
    r"\d{1,2}(?:st|nd|rd|th)?\b"
    r"|\b20\d\d-\d\d-\d\d\b"
    r"|\b(?:in|since|from) (?:january|february|march|april|may|june|july|"
    r"august|september|october|november|december|early|mid|late)\b)")

# Section 4.5 of the design: never claim a check that did not happen.
_PROVENANCE = re.compile(
    r"(?i)\s*(?:[,\-;:]\s*)?\b(?:as of today|as of now|as of this "
    r"(?:morning|afternoon|evening|week)|currently|latest|"
    r"according to [A-Za-z0-9 .&'-]{2,30}|"
    r"\(?sources?:[^)]{0,80}\)?)\b")

_HEDGE = re.compile(
    r"(?i)\b(?:not checked|unchecked|unverified|unable to verify|"
    r"could not verify|couldn'?t verify|cannot verify|no way to check|"
    r"quoted from a search result)\b")


def _value_of(sentence: str, sh: "Shape") -> str:
    """The value a sentence asserts, as the sentence spells it. The shape's
    own match when it carries the value, otherwise the first money or
    number span."""
    m = sh.pattern.search(sentence)
    if m and re.search(r"\d", m.group(0)):
        return m.group(0)
    m2 = re.search(r"(?:[\u20b9$\u20ac\u00a3]\s?|\bRs\.?\s?)?\d[\d,.]*", sentence)
    return m2.group(0) if m2 else ""


@dataclass(frozen=True)
class Claim:
    sentence: str
    shape: str
    subject: str
    attributed: bool


def _shape_of(sentence: str) -> Shape | None:
    for sh in SHAPES:
        if not sh.pattern.search(sentence):
            continue
        if sh.needs_cue and not _LIVE_CUE.search(sentence):
            continue
        return sh
    return None


# A reply can be a figure and nothing else - "12060 (22 carat per gram in
# Pune, 10 December 2026)" - and no shape above matches it: money needs a
# currency marker, version needs a dot. The numeric path used to fall
# through untouched, so the quoted-only sentence that the prose path carried
# on the turn before was dropped for no reason but the answer's shape
# (REG-231, 12-10). A figure that opens the sentence is a claim like any
# other, and after a search with no page behind it, it is a quotation.
_BARE_FIGURE = re.compile(
    r"^\s*[\u20b9$\u20ac\u00a3]?\s?\d[\d,]*(?:\.\d+)?\b")
_PAREN = re.compile(r"\(([^)]{2,120})\)")


def _figure_parts(sentence: str) -> tuple:
    """(value, subject) for a sentence that opens with a bare figure.

    The subject comes from the sentence's own words - the parenthetical the
    figure was explained in, or the words after it - because a marker with a
    subject invented for it is the constant sentence wearing a hat."""
    m = _BARE_FIGURE.match(sentence)
    if not m:
        return "", ""
    val = m.group(0).strip()
    rest = sentence[m.end():].strip(" .,:;-")
    par = _PAREN.search(rest)
    if par:
        subj = par.group(1).split(",")[0].strip()
    else:
        subj = " ".join(w for w in _tokens(rest)
                        if w.lower() not in _STOP)[:60].strip()
    return val, (subj or "that figure")


_STOP = {
    "i", "we", "you", "it", "its", "they", "that", "this", "there", "here",
    "the", "a", "an", "and", "but", "so", "also", "now", "currently",
    "today", "right", "is", "are", "was", "were", "has", "have", "had",
    "will", "would", "can", "could", "should", "may", "might", "must", "do",
    "does", "did", "for", "of", "in", "on", "at", "to", "from", "with",
    "about", "as", "if", "when", "then", "than", "more", "less", "very",
    "just", "only", "still", "even", "never", "always", "all", "any",
    "some", "my", "your", "our", "their", "his", "her", "per", "each",
    "every", "not", "no", "be", "been", "being", "get", "gets", "got",
    "gives", "give", "say", "says", "said", "think", "know",
}

# words that end the noun phrase: the claim is about what comes before them
_VERB_END = {
    "resets", "reset", "costs", "cost", "charges", "charge", "runs", "run",
    "opens", "closes", "departs", "arrives", "starts", "ends", "gives",
    "takes", "went", "goes", "hits", "rose", "rises", "fell", "falls",
    "climbed", "dropped", "closed", "opened", "holds", "offers", "sits",
    "released", "shipped", "launched", "became", "becomes", "wins", "won",
}


def _tokens(s: str) -> list:
    return re.findall(r"[A-Za-z0-9'&.,\u20b9$\u20ac\u00a3%-]+", s or "")


def subject_of(sentence: str, sh: Shape) -> str:
    """The noun phrase the claim is about, taken from the sentence itself.

    Empty when the sentence gives nothing to name, and then the caller does
    not state the value: a marker with no subject is the constant again.
    """
    m = sh.pattern.search(sentence)
    if not m:
        return ""
    before = _tokens(sentence[:m.start()])
    head = []
    for w in reversed(before):
        if w.lower() in _STOP:
            if head:
                break
            continue
        head.insert(0, w)
        if len(head) >= 3:
            break
    matched = _tokens(m.group(0))
    after = []
    for w in _tokens(sentence[m.end():]):
        if w.lower() in _STOP or w.lower() in _VERB_END:
            break
        after.append(w)
        if len(after) >= 2:
            break
    if sh.code == "money":
        # the value is what the marker withholds, so it is never part of
        # the subject: "the fare", not "fare Rs 7,219"
        words = head or [w for w in matched if not w[0].isdigit()][:1]
    else:
        words = head + matched + after
    out = " ".join(words).strip()
    # a subject that is only numbers or only the matched shape word says
    # nothing about WHICH value is meant
    if not re.search(r"[A-Za-z]", out):
        return ""
    if out.lower() in {w.lower() for w in matched} and not head:
        return ""
    return out[:60]


def claims(reply: str) -> list:
    out = []
    for s in split_sentences(reply or ""):
        sh = _shape_of(s)
        if sh is None:
            continue
        out.append(Claim(s, sh.code, subject_of(s, sh),
                         bool(_ATTRIBUTED.search(s))))
    return out


def split_sentences(text: str) -> list:
    return [s for s in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if s]


def sentences_with_seps(text: str) -> list:
    """(sentence, separator-after) pairs. The separator is kept so a rewrite
    can put the answer back together with the line structure it arrived in:
    a list and a code fence are separated by newlines, and joining sentences
    with a space flattened every one of them (12-16)."""
    parts = re.split(r"(?<=[.!?])(\s+)", (text or "").strip())
    out = []
    i = 0
    while i < len(parts):
        sent = parts[i]
        sep = parts[i + 1] if i + 1 < len(parts) else ""
        if sent or sep:
            out.append((sent, sep))
        i += 2
    return [(s, sp) for s, sp in out if s or sp]


def _drop_provenance(sentence: str) -> str:
    out = _PROVENANCE.sub("", sentence)
    out = re.sub(r"\s{2,}", " ", out).strip(" ,;:-")
    if out and not out.endswith((".", "!", "?")):
        out += "."
    return out


def _is_hedge_only(sentence: str) -> bool:
    return (bool(_HEDGE.search(sentence))
            and not re.search(r"\d", sentence)
            and len(_tokens(sentence)) <= 20)


def _drop_hedge(sentence: str) -> str:
    out = re.sub(r"(?i)\s*[-,;:]?\s*(?:treat (?:that|them|it|these|those) as "
                 r"unverified|as unverified|unverified|not checked(?: yet)?|"
                 r"quoted from a search result(?:,? not read off the page)?)"
                 r"\b\.?", "", sentence)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out or sentence


def from_user(sentence: str, user_text: str = "") -> bool:
    """True when every figure the sentence asserts is one the user gave us.

    His own budget, deadline or headcount is his record, not a live claim: it
    cannot go stale behind our back and no page carries it. A sentence that
    rewrites his number, or asserts one he never gave, is not covered.

    THE FIGURE IS COMPARED AS A VALUE (12-19): the numbers were reduced to
    bare digits, so "1.5 million" and "15 million" were one figure and
    "1,299" and "1299" were two. They are compared the way the documents and
    the web check compare them (figures.py): by value and unit, so a decimal
    stays a decimal and a currency stays a currency.
    """
    from . import figures as _figures
    if not user_text:
        return False
    mine = _figures.figures(sentence)
    return bool(mine) and not _figures.missing(mine,
                                               _figures.figures(user_text))


def back_claims(reply: str, *, fetched_ok: bool, searched: bool = False,
                need: str | None = None, append: bool = False,
                when: str = "", user_text: str = "") -> tuple:
    """Layer 2 on the reply: what it asserts, against what the turn did.

    Returns (reply, records). A claim the turn cannot support is replaced
    by the composed unknown sentence in its own place, never by a trailing
    blanket line, and a marker cannot survive a successful fetch.

    ``fetched_ok`` means a page came back with content this turn. ``searched``
    means a search ran and no page was read: the value is then a quotation,
    which is its own state rather than verified-now, because no page was
    opened.
    """
    if not reply:
        return reply, []
    tried = (" (I looked and nothing came back that carries it)" if searched
             else "")
    out, records = [], []
    pending: dict = {}
    pending_at: list = []       # (index in out, state) for each hedged claim
    mixed = False               # a claim in this reply needs no hedge
    for s, sep in sentences_with_seps(reply):
        if not fetched_ok and _PROVENANCE.search(s):
            # the sentence claims a check this turn did not make; the claim
            # goes, and whatever the sentence still asserts is read again
            s = _drop_provenance(s)
            if not s:
                records.append({"proposition": "", "class": "L",
                                "action": "drop-claim", "retrieved": False,
                                "state": UNKNOWN})
                continue
        sh = _shape_of(s)
        if sh is None and searched and not fetched_ok:
            # the numeric path: a figure with no currency marker and no
            # version dot used to keep its value and lose the sentence that
            # says where it came from, while the same turn's prose answer
            # carried it (REG-231). A number with a city and a date beside
            # it is exactly where a reader assumes a page was read.
            val, subj = _figure_parts(s)
            line = compose(QUOTED, subj, value=val) if (val and subj) else None
            if line:
                out.append((line, sep))
                records.append({"proposition": subj, "class": "L",
                                "action": "answer-quoted", "retrieved": True,
                                "tool": "web_search", "state": QUOTED})
                continue
        if sh is None:
            if fetched_ok and _is_hedge_only(s):
                records.append({"proposition": s[:60], "class": "L",
                                "action": "drop-marker", "retrieved": True,
                                "state": VERIFIED})
                continue
            out.append((s, sep))
            continue
        subject = subject_of(s, sh)
        if fetched_ok:
            out.append((_drop_hedge(s), sep))
            mixed = True
            records.append({"proposition": subject or s[:60], "class": "L",
                            "action": FETCH, "retrieved": True,
                            "state": VERIFIED})
            continue
        if searched and subject:
            # the only retrieval this turn was a search: a search engine's
            # quotation of a page nobody opened, so the value may stay and
            # the label that says what it is must stay with it
            val = _value_of(s, sh)
            if append:
                # the sentence stays exactly as written; its state is
                # stated once at the end, scoped to the claims it covers
                out.append((s, sep))
                if QUOTED_CLAUSE not in s:
                    pending[QUOTED] = pending.get(QUOTED, 0) + 1
                    pending_at.append((len(out) - 1, QUOTED))
                records.append({"proposition": subject, "class": "L",
                                "action": "answer-quoted", "retrieved": True,
                                "tool": "web_search", "state": QUOTED})
                continue
            else:
                line = compose(QUOTED, subject, value=val) if val else (
                    s.rstrip(" .!?") + ", " + QUOTED_CLAUSE + ".")
            if line:
                out.append((line, sep))
                records.append({"proposition": subject, "class": "L",
                                "action": "answer-quoted", "retrieved": True,
                                "tool": "web_search", "state": QUOTED})
                continue
        if from_user(s, user_text):
            # a figure he supplied in this conversation is ground: no hedge,
            # no "not checked", no request for a page that cannot carry it
            # (live 12-15: his own "budget of 5000" came back hedged)
            out.append((s, sep))
            mixed = True
            records.append({"proposition": subject or s[:60], "class": "R",
                            "action": DATED, "retrieved": False,
                            "state": DATED_STATE})
            continue
        if _ATTRIBUTED.search(s):
            # the sentence carries who said it or when: dated, not a claim
            # about the present
            out.append((s, sep))
            mixed = True
            records.append({"proposition": subject or s[:60], "class": "R",
                            "action": DATED, "retrieved": False,
                            "state": DATED_STATE})
            continue
        if append:
            out.append((s, sep))
            if "not checked" not in s:
                pending[UNKNOWN] = pending.get(UNKNOWN, 0) + 1
                pending_at.append((len(out) - 1, UNKNOWN))
            records.append({"proposition": subject or s[:60], "class": "L",
                            "action": DECLARE, "retrieved": False,
                            "state": UNKNOWN, "dropped": False})
            continue
        else:
            line = compose(UNKNOWN, subject, tried=tried, need=need)
        records.append({"proposition": subject or s[:60], "class": "L",
                        "action": DECLARE, "retrieved": False,
                        "state": UNKNOWN,
                        "dropped": line is None})
        if line is None:
            continue        # no subject: the value is not stated at all
        out.append((line, sep))
    if pending:
        need_txt = need or CLASSES["L"].need

        def _hedge(state: str, n: int) -> str:
            # the subject now sits mid-sentence ("I have not checked that"),
            # so it is lowercased where it lands there and capitalised only
            # in the template that still opens with it
            if state == QUOTED:
                return APPEND_QUOTED.format(
                    those="That is" if n == 1 else "Those are",
                    them="it" if n == 1 else "them")
            # the join is normalised here, not left to the caller: a scope
            # word without its leading space glues onto the previous word
            # ("thosethis turn"), and that is unreadable in a reply
            _w = str(when or "").strip()
            return APPEND_UNKNOWN.format(
                those="that" if n == 1 else "those",
                them="it" if n == 1 else "them",
                when=f" {_w}" if _w else "", need=need_txt)

        if mixed:
            # a reply that mixes checked and unchecked claims: the hedge
            # sits after the run of claims it covers, so it cannot read as
            # covering the checked sentence between two runs (main 12-10)
            runs: list = []
            for idx, state in sorted(pending_at):
                if runs and runs[-1][1] == state \
                        and idx == runs[-1][2] + 1:
                    runs[-1][2] = idx
                    runs[-1][3] += 1
                else:
                    runs.append([state, state, idx, 1])
            for _i, state, last, n in sorted(runs, key=lambda r: r[2],
                                             reverse=True):
                out.insert(last + 1, (_hedge(state, n), " "))
        else:
            # every claim unchecked: one hedge at the end covers them all,
            # because three copies of the same sentence read as hedging
            # everything (main 12-10)
            for state, n in pending.items():
                out.append((_hedge(state, n), sep))
    # the separators are the answer's own: a blank line stays a blank line,
    # a newline inside a list or a fence stays where it was written. A line
    # this function appends has no separator of its own, so it gets one
    # space and never glues onto the word before it.
    text = ""
    for t, sp in out:
        piece = f"{t}{sp}"
        if text and piece and not text[-1].isspace() \
                and not piece[0].isspace():
            text += " "
        text += piece
    return text.strip(), records


# ------------------------------------------------------------- counts
#
# A count is a claim about the run's own record, so it is either read off
# that record or not stated: "all six" over five rows is the same failure as
# a fare with no page behind it, one level up. The record supplies the only
# numbers that may appear.

COUNT_UNIT = re.compile(
    r"(?i)\b(?:flights?|rows?|options?|results?|pages?|routes?|hotels?|"
    r"trains?|buses?|shops?|stores?|items?|files?|sources?|listings?|"
    r"tickets?|seats?|entries|lines?)\b")

_COUNT_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                "eleven": 11, "twelve": 12, "a dozen": 12, "both": 2,
                "a pair": 2}

_COUNTED = re.compile(
    r"(?i)\b(\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|a dozen|both|a pair)\s+"
    r"(?:of\s+(?:the\s+|these\s+|those\s+)?(\d{1,3}|" + "|".join(
        [k for k in _COUNT_WORDS if " " not in k]) + r")\s+)?"
    r"(?:flights?|rows?|options?|results?|pages?|routes?|hotels?|trains?|"
    r"buses?|shops?|stores?|items?|files?|sources?|listings?|tickets?|"
    r"seats?|entries|lines?)\b")

# "all six" / "all of them" / "every one of the six": an aggregate over the
# whole set, which is a count equal to the set's size
_COUNT_ALL = re.compile(
    r"(?i)\b(?:all|every one of|each of|none of)\s+(?:the\s+|these\s+|"
    r"those\s+)?(\d{1,3}|one|two|three|four|five|six|seven|eight|nine|"
    r"ten|eleven|twelve|them|these|those|its|the)\b")

# a sentence that points at the run's own material rather than the world
_POINTS_AT_RUN = re.compile(
    r"(?i)\b(?:the page|these pages|this page|the pages? (?:i|we) read|"
    r"this run|the run|i (?:read|found|checked|counted|got)|we (?:read|"
    r"found|checked)|the table|the rows?|above|listed|lists|holds?|"
    r"returned|results? (?:i|we) (?:got|saw))\b")


def _num(tok: str) -> int | None:
    tok = (tok or "").strip().lower()
    if tok.isdigit():
        return int(tok)
    return _COUNT_WORDS.get(tok)


def counts_asserted(sentence: str) -> list:
    """The counts a sentence asserts, as integers, from the words it uses."""
    out = []
    for m in _COUNTED.finditer(sentence or ""):
        for tok in (m.group(1), m.group(2)):
            n = _num(tok) if tok else None
            if n:
                out.append(n)
    for m in _COUNT_ALL.finditer(sentence or ""):
        n = _num(m.group(1))
        if n:
            out.append(n)
    return out


def count_subject(sentence: str) -> str:
    """The thing being counted, as the sentence names it."""
    m = COUNT_UNIT.search(sentence or "")
    if m:
        return m.group(0).lower()
    return "how many"


def count_line(subject: str, held: dict) -> str:
    """The honest sentence when a count is not in the run's record.

    It names the numbers the record does hold, so the reader can see what
    was counted and what was not: a sentence that could be emitted on any
    turn is not evidence of anything.
    """
    subject = (subject or "how many").strip()
    subject = subject[0].upper() + subject[1:] if subject else "How many"
    parts = []
    rows, pages, results = (int(held.get("rows") or 0),
                            int(held.get("pages") or 0),
                            int(held.get("results") or 0))
    if rows:
        parts.append(f"{rows} row{'' if rows == 1 else 's'}")
    if pages:
        parts.append(f"{pages} page{'' if pages == 1 else 's'} read")
    if results:
        parts.append(f"{results} search result"
                     f"{'' if results == 1 else 's'}")
    if parts:
        return (f"{subject}: I can't count that from this run - it holds "
                + ", ".join(parts) + " - so I won't give a number.")
    return (f"{subject}: nothing this run read lets me count them, so I "
            "won't give a number.")


def count_earned(sentence: str, held: dict) -> bool:
    """Whether every count the sentence asserts is one the record holds."""
    want = counts_asserted(sentence)
    if not want:
        return True
    have = {int(held.get(k) or 0) for k in ("rows", "pages", "results")}
    have.discard(0)
    return all(n in have for n in want)


# A sentence that cites the run's own per-item records - a refusal id beside
# the word refusal - is the evidence, not a summary over it: each id names a
# record the reader can check, so the count in that sentence counts named
# records. Withdrawing such a sentence deletes the answer along with the
# count (delivery 12-10: a five-row report naming r-4471 to r-4475 reached
# him as a count disclaimer and a stop line).
_REFUSAL_CITED = re.compile(
    r"(?i)\brefus(?:al|ed|als)\b[^.]{0,240}?\b[a-z]{1,2}-\d{2,}\b")


def cites_refusals(sentence: str) -> bool:
    """Whether the sentence names the run's own refusals one by one."""
    return bool(_REFUSAL_CITED.search(sentence or ""))


def points_at_run(sentence: str) -> bool:
    return bool(_POINTS_AT_RUN.search(sentence or ""))


# ------------------------------------------------------------- the ask
#
# A short ask whose subject is a live value cannot be answered from a lane
# with no tools: the only thing standing between it and a memory answer was
# the model's compliance with DEFER. It takes its normal turn instead.

_ASK_LIVE = re.compile(
    r"(?i)(?:\b" + _LIVE_WORDS + r"\b|weather|score|status|in stock|"
    r"out of stock|running (?:now|today)|open now|how much (?:is|are) "
    r"(?:a |the )?(?:litre|kg|gold|silver|diesel|petrol|bitcoin))")


def live_ask(text: str) -> bool:
    """True when the ask names a subject a stored answer cannot own."""
    return bool(_ASK_LIVE.search(text or ""))


def quick_ok(text: str) -> bool:
    """Whether a short ask may use the tool-less quick lane at all."""
    return not live_ask(text)
