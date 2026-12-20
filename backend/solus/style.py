"""Reply style the owner wants, applied in code so it holds whatever the
model wrote (BEHAVIOUR-FROM-INS-CHATS G2, A4, P): no praise or eager
openers, no emoji unless he used one, no markdown headers or bold."""
import re

_OPENER = re.compile(
    r"^\s*(?:(?:great|good|excellent|fantastic|awesome|interesting|nice|"
    r"wonderful) (?:question|point|catch|idea)|absolutely|certainly|"
    r"of course|sure thing|sure|definitely|no problem|happy to help|"
    r"i'?d be happy to help|i'?d be glad to help|great|awesome|perfect)"
    r"\s*[!.,:\-]+\s*", re.I)
#: A reply that opens with a link must not be re-cased. Most clients cope
#: with "Http://" and some do not, and a one-time link that will not open is
#: a dead end for him (issue #63). The schemes are matched, not the host, so
#: a sentence opening with an ordinary word is still capitalised.
_URL_LEAD = re.compile(r"(?i)^(?:https?|ftp|mailto|tel|sms):|^www\.")


def case_lead(text: str) -> str:
    """The first letter of a sentence is upper-cased, unless the sentence
    opens with a link: a URL is case-sensitive in its scheme and in its
    path, so re-casing one breaks it."""
    if text and text[0].islower() and not _URL_LEAD.match(text):
        return text[0].upper() + text[1:]
    return text


_EMOJI = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF"
    "\U0000FE0F\U0000200D]")
_HEADER = re.compile(r"(?m)^\s{0,3}#{1,6}\s+")
_RESTATE = re.compile(
    r"^(?:you(?:'ve| have)? asked|you asked|your (?:question|ask|request)|"
    r"you wanted|you(?:'re| are) asking|the (?:ask|question) (?:was|is)|"
    r"you want(?:ed)? to know)\b", re.I)
_DIGIT = re.compile(r"\d")
_WORD = re.compile(r"[a-z0-9']+")
#: Words a restatement adds and no answer is made of: the frame around his
#: words, not something the sentence is saying. Anything outside this set
#: that he did not write means the sentence carries new information - a
#: name, a date, a verb-object - and it stays.
_FRAME = frozenset("""
asked asking ask wants wanted want know knows question questions request
requested said says tell told find finding look looking check checking help
please about whether which what when where why how your you yours the a an
and or but for with from that this these those there here would could should
can will shall was were is are be been being have has had do does did done
just only also really actually any some all out get getting again back now
then on in at to of by as it its
""".split())
#: A sentence that opens with one of these needs the sentence before it: the
#: subject lives there, and dropping it would leave a reply with no subject.
_ORPHAN = re.compile(r"^\s*(?:it|its|that|this|they|them|those|these|he|she|"
                     r"there)\b", re.I)


def _content_words(text: str) -> list:
    """The words that carry meaning, compared by a six-letter stem.

    The stem is what lets "summarise" in his message and "summarised" in the
    reply count as the same word; two different words that share six letters
    are close enough for this check, and the cost of being wrong is that a
    sentence is kept rather than dropped.
    """
    out = []
    for w in _WORD.findall((text or "").lower()):
        if len(w) > 3 and w not in _FRAME:
            out.append(w[:6])
    return out


def _restates_the_ask(sentence: str, user_text: str) -> bool:
    """Whether this sentence is his ask handed back rather than an answer.

    Three conditions, and all of them have to hold:

    * no figure in it - "Delhi: 4,120 on the 6am" echoes his words and is
      the answer;
    * no content word he did not write - a name, a place, a date or a verb
      the sentence adds means it is saying something;
    * it opens like a restatement, or nearly every word of it came from his
      message.
    """
    text = (sentence or "").strip()
    if not text or _DIGIT.search(text):
        return False
    words = _content_words(text)
    ask = set(_content_words(user_text))
    if any(w not in ask for w in words):
        return False
    if _RESTATE.match(text):
        return True
    if not ask or len(words) < 2:
        return False
    return sum(1 for w in words if w in ask) / len(words) >= 0.7


def _drop_restated_opening(text: str, user_text: str) -> str:
    """The reply's opening sentence goes when it only hands his ask back.

    Only the first sentence of the first line, and never when it would
    empty the reply: the rest of what he wrote stays exactly as it was.
    """
    if not text.strip():
        return text
    head, sep, rest = text.partition("\n")
    m = re.match(r"^(\s*)(.*?[.!?])(\s*)(.*)$", head, re.S)
    if not m or not m.group(4).strip():
        return text
    if not _restates_the_ask(m.group(2), user_text):
        return text
    body = m.group(4)
    if _ORPHAN.match(body):
        # the subject lives in the sentence that would go: "The vps is up.
        # It answered in 40ms." keeps both or says nothing
        return text
    body = body[:1].upper() + body[1:] if body[:1].islower() else body
    return body + (sep + rest if sep else "")

_BOLD = re.compile(r"\*\*(.+?)\*\*")

# MACHINERY VOCABULARY (12-19, backlog "Never narrates its own machinery").
# Words that name how the product works rather than what he asked for: a reply
# that says "the worker is running" tells him about our plumbing. The guard is
# deliberately narrow in where it fires (see narrates_machinery): the words
# alone are not enough, because "the workers at the site" and "the app" are
# ordinary sentences and dropping them would be the worse failure.
_MACHINERY = re.compile(
    r"(?i)\b(?:sub-?agents?|agents?|workers?|tool[ -]?calls?|mcp\b|"
    r"context window|prompts?|llms?|toolset|tool call|tool-use)\b")
_SELF_REFERENCE = re.compile(r"(?i)\b(?:i|i'm|i'll|i've|my|me|we|we're|"
                             r"we'll|our)\b")
#: A machinery word plus one of these is a progress report about our own work
#: even without a first person: "the worker is running" narrates, "the workers
#: at the site are on strike" does not.
_PROGRESS = re.compile(
    r"(?i)\b(?:is|are|was|were|has|have|had)\s+(?:now\s+)?(?:running|"
    r"started|finished|queued|retrying|failed|working|spinning)\b|"
    r"\bspin(?:ning)? up\b|\bqueued\b|\bretrying\b")
#: "Step 1: ...", "Step two: ..." - a step label at the start of a line is
#: narration by construction; a numbered list ("1. the cheap fare") is not.
_STEP_LABEL = re.compile(r"(?i)^\s*step\s*(?:\d+|one|two|three|four|five)\b"
                         r"\s*[:.)-]?")
#: "the letting agent", "the travel agent", "the estate agent" - the everyday
#: noun, not our machinery. Removed before the machinery match so the sentence
#: cannot be dropped for using the word in its ordinary sense (review, 12-19).
_ORDINARY_AGENT = re.compile(
    r"(?i)\b(?:letting|travel|estate|ticket|booking|insurance|sales|press|"
    r"customs|secret|literary|booking)\s+agents?\b")


#: The verbs that name our own work when they appear inside a step label.
_OUR_WORK = re.compile(
    r"(?i)\b(?:search|fetch|look\s+up|lookup|check|compare|find|scan|read|"
    r"query|browse|research|pull|collect|gather)\b")
#: ...unless the step is addressed to him: "Step 1: search your inbox".
_SECOND_PERSON = re.compile(r"(?i)\b(?:you|your|yours)\b")


def narrates_machinery(text: str) -> str:
    """The fragment that narrates our machinery, or "" when there is none.

    Two shapes count, and only two:

    * a line that opens with a step label - "Step 1: search the fares";
    * a sentence that names a machinery word AND either refers to us doing it
      or reports our progress - "I'll spin up a worker", "my tool call
      failed", "the worker is running". That second half is what separates it
      from an ordinary sentence that happens to use the word: "the workers at
      the site are on strike", "the app is open", "I'll check the fares" all
      stay.

    Returns the fragment rather than a bool so a caller can say what it
    caught, and so a test can assert which part fired."""
    text = str(text or "")
    # A LABELLED STEP IS NARRATION WHEN THE STEP IS OUR WORK, not his (review,
    # 12-19). "Step 1: search the fares" narrates what the product is doing;
    # "Step 1: turn the boiler off" is an instruction to him and must survive,
    # so the label alone is not enough and the verb inside it decides.
    steps = [ln for ln in text.split("\n") if _STEP_LABEL.match(ln)]
    for ln in steps:
        if _MACHINERY.search(ln) or (_OUR_WORK.search(ln)
                                     and not _SECOND_PERSON.search(ln)):
            return ln.strip()[:120]
    ordinary = _ORDINARY_AGENT.sub(" ", text)
    for sentence in re.split(r"(?<=[.!?])\s+", ordinary):
        if _MACHINERY.search(sentence) and (
                _SELF_REFERENCE.search(sentence)
                or _PROGRESS.search(sentence)):
            return sentence.strip()[:120]
    return ""


def clean_reply(reply: str, user_text: str = "") -> str:
    from .msgshape import map_outside_fences

    out = reply or ""
    for _ in range(2):          # "Great question! Absolutely! ..."
        new = _OPENER.sub("", out, count=1)
        if new == out or not new.strip():
            break
        out = new
    if out is not reply:
        out = case_lead(out)
    if user_text:
        out = _drop_restated_opening(out, user_text)
    if not _EMOJI.search(user_text or ""):
        # an emoji printed by a snippet is part of the snippet, not tone
        out = map_outside_fences(out, lambda t: _EMOJI.sub("", t))
    # the markers come off prose, never off code: a `#` at column zero is
    # a comment and `**kwargs` is a call, and this pass runs on every reply
    # before it is stored (12-16)
    def markup_off(t: str) -> str:
        return _BOLD.sub(r"\1", _HEADER.sub("", t))

    out = map_outside_fences(out, markup_off)
    return re.sub(r"[ \t]+\n", "\n", out).strip() or (reply or "")
