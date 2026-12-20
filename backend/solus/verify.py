"""Check a worker's claims against what the run actually did.

The acceptance verifier kept catching this class by hand: a worker reporting
"done" with no artifact behind it, or naming a file it never produced. The
result line is the front's to send, so the front checks it first, at the one
point where a finished run becomes something he reads (`Solus._deliver`).

The evidence is the app's own record, never the worker's word:

- the audit rows every worker tool call writes (`actor='worker#<id>'`, with
  the ok flag the tool's own result set), so a send or a store write is
  checkable across a process boundary;
- the files the run actually produced (the delivered list, plus the task
  row's own files), and the file names the claiming sentence itself names -
  a name that exists on disk backs its sentence even when the list is empty.

Three classes, the ones the row names: a file it says it made, something it
says it sent, and a write it says it made to the store. The rules:

- a claim with no evidence behind it is replaced by what was not found, and
  the sentences that carried it come out;
- a claim that names no artifact or effect is not checked at all, and when
  the record itself cannot be read nothing is asserted either way - the
  check never invents a verification it did not make;
- a check that errors is not a pass: the claiming sentences still come out
  and the line says the claim could not be checked.
"""
from __future__ import annotations

import os
import re

# WHAT BACKS A SEND CLAIM IS AN OUTCOME, NOT A TOOL NAME (#289, 12-20).
#
# This list used to hold tool names, and the audit row's ok flag is "the
# result does not start with error/denied/no such/no task". So a tool whose
# own result says "Gmail accepted the request ... I cannot confirm it went"
# wrote a successful row, and with its name here that row backed "Sent it to
# Ana" for a message the channel never confirmed. The act has to be the one
# the send writes, only where the channel's own record has the message.
#
# TWO FLOORS, NAMED APART (#289's pattern, one door over). A channel that
# gives back an id proves it has the words: that is `send_confirmed`. A
# channel with no id to give - SMTP is the one in the product - can only say
# the server took the message, so it writes `send_accepted`, whose evidence
# is that acceptance and says in so many words that there is no id. Both back
# "I emailed X"; neither claims more than the row behind it.
SEND_ACTS = frozenset({"send_confirmed", "send_accepted"})

# the two acts a send writes for itself, and the floor each one stands on
SEND_CONFIRMED = "send_confirmed"     # the channel gave back an id
SEND_ACCEPTED = "send_accepted"       # it took the message and has no id

# A SENTENCE THAT NAMES A CHANNEL IS BACKED ONLY BY THAT CHANNEL (12-20).
# Two floors in one set is still one set: with `send_accepted` alone - an SMTP
# acceptance and nothing else - "Sent it to Suresh on WhatsApp." was backed,
# which is the same coarseness one level down. The act's evidence names the
# channel it came from (`channel=gmail ...`, `channel=mailbox ...`), and a
# sentence that names a channel needs that one in the record. A sentence that
# names none is backed by any send act, which is the old rule where it is
# still true.
# A CHANNEL WORD IS A VERB OR A PREPOSITION'S OBJECT, NEVER A BARE NOUN
# (12-20 review). The first cut matched any of these words, so "I sent Ana the
# text." named sms because of the noun - ordinary English in a product whose
# business is documents, and "the text of the lease" is how a person says it -
# and a real Gmail send could not back it. So: a verb form (emailed, mailed,
# texted), or the word after on/by/via/through ("on WhatsApp", "by email").
_CHANNEL_AFTER = re.compile(
    r"(?i)\b(?:on|by|via|through)\s+(?:the\s+)?"
    r"(whatsapp|telegram|gmail|e-?mail|mail|sms|texts?)\b")

_CHANNEL_VERB = re.compile(r"(?i)\b(e-?mailed|mailed|texted)\b")

_CHANNEL_FAMILY = {
    "whatsapp": ("whatsapp",),
    "telegram": ("telegram",),
    "gmail": ("gmail",),
    "email": ("gmail", "mailbox"),
    "mail": ("gmail", "mailbox"),
    "sms": ("sms",),
    "text": ("sms",),
}

_CHANNEL_EVIDENCE = re.compile(r"\bchannel=([a-z][a-z0-9_-]*)")


def _family(word: str) -> tuple:
    w = str(word or "").lower().replace("-", "")
    w = {"emailed": "email", "mailed": "mail", "texted": "text"}.get(w, w)
    if w != "sms":
        w = re.sub(r"s$", "", w)
    return _CHANNEL_FAMILY.get(w, ())


def channels_named(sentence: str) -> set:
    """The channels a sentence names, as the names an act's evidence uses.

    Only a verb ("emailed", "texted") or a preposition's object ("on
    WhatsApp", "by email") names a channel: a bare noun is the language a
    person writes in, not a claim about where the message went.
    """
    text = str(sentence or "")
    out = set()
    for m in _CHANNEL_VERB.finditer(text):
        out.update(_family(m.group(1)))
    for m in _CHANNEL_AFTER.finditer(text):
        out.update(_family(m.group(1)))
    return out


def channels_of(details) -> set:
    """The channels a set of audit details records, from `channel=<name>`."""
    out = set()
    for d in details or ():
        for m in _CHANNEL_EVIDENCE.finditer(str(d or "")):
            out.add(m.group(1).lower())
    return out


def channel_backs(sentence: str, channels) -> bool:
    """Whether the recorded channels can back what this sentence names."""
    named = channels_named(sentence)
    if not named:
        return True
    return bool(named & set(channels or ()))


def record_send(store, action: str, evidence: str, *, task_id=None,
                msg_id=None) -> bool:
    """Write the row a send records for itself. True when it was written.

    Keyed the way the claim check looks a row up, in each lane: the front's
    rows carry `msg=<the message the turn answers>` (agent._front_acts), and
    a worker's are read by actor (agent._worker_acts). The evidence is the
    channel's own word, and it is the only thing that makes the row mean a
    send happened - so nothing else in the product writes these actions.
    """
    if store is None or not action:
        return False
    actor = f"worker#{task_id}" if task_id is not None else "front"
    detail = str(evidence or "")
    if msg_id is not None:
        try:
            detail = "msg=%d %s" % (int(msg_id), detail)
        except (TypeError, ValueError):
            pass
    try:
        store.audit_add(actor, action, detail, True)
    except Exception:      # noqa: BLE001 - a record, never the reply
        return False
    return True

# what a tool call that actually writes to the store is called
STORE_ACTS = frozenset({
    "remember", "memory_update", "memory_file", "commitment", "constraint",
    "skill_save", "skills_admin", "note_write", "write_file", "pdf",
    "file_done",
})

# what a tool call that actually READS something is called. A report that says
# it verified or checked something is claiming one of these ran, and a run
# with none of them in its record has nothing behind that claim (12-18).
READ_ACTS = frozenset({
    "read_file", "read_document", "read_receipt", "list_files",
    "search_files", "documents", "project_map", "web_fetch", "web_search",
    "web_research", "mail_read", "mail_search", "calendar_list",
    "drive_read", "drive_list", "docs_read", "memory_file", "recall",
    "history_search",
})

# the claim that a check happened: "I verified the contents", "I checked the
# file". It is its own class because it is the one a bookkeeping line makes
# when the step that would have done the reading was refused.
_VERIFY = re.compile(
    r"(?i)\b(?:i|we)(?:'ve|'d| have| had)?\b[^.!?]{0,40}?\b(?:verified|"
    r"checked|confirmed|validated|reviewed|inspected|cross-checked)\b"
    r"|\b(?:has|have|was|were) been\s+(?:verified|checked|confirmed|"
    r"validated)\b")

# a past-tense first person claim: "I've saved", "we built", "I sent"
_PAST = re.compile(
    r"(?i)\b(?:i|we)(?:'ve|'d| have| had)?\b[^.!?]{0,50}?\b(?:made|created|"
    r"built|written|wrote|saved|produced|generated|exported|downloaded|"
    r"attached|sent|emailed|e-mailed|mailed|messaged|texted|forwarded|"
    r"replied|invited|stored|recorded|logged|noted|added|updated|put)\b")

# the same claim in the passive voice a report often uses: "the PDF is
# attached", "the report has been saved"
_STATE = re.compile(
    r"(?i)\b(?:the|a|your)\s+(?:file|pdf|report|document|docx|csv|"
    r"spreadsheet|sheet|deck|slides?|image|photo|folder)\b[^.!?]{0,40}?"
    r"\b(?:is|was|has been|have been)\s+(?:saved|created|made|ready|"
    r"attached|produced|sent|written)\b")

# the object of a claim, per class
_OBJECT = {
    "file": re.compile(
        r"(?i)\b(?:file|pdf|report|document|docx|csv|spreadsheet|sheet|deck|"
        r"slides?|image|photo|png|jpe?g|folder|copy)\b"
        r"|\.(?:pdf|docx|xlsx|pptx|csv|txt|md|png|jpe?g|zip)\b"),
    "send": re.compile(
        r"(?i)\b(?:email|e-mail|mail|message|reply|invite|invitation|text|"
        r"whatsapp|telegram|dm)\b"),
    "store": re.compile(
        r"(?i)\b(?:memory|memories|remembered|store|commitment|reminder|"
        r"preference|fact|skill|notes?)\b"),
}

# a sentence that says the opposite is not a claim
_NEGATED = re.compile(
    r"(?i)\b(?:not|no|never|couldn'?t|could not|can'?t|cannot|didn'?t|"
    r"did not|wasn'?t|was not|unable|failed|fails?|without|nothing)\b")

# a file name, with no spaces: "the summary as lease.pdf" names lease.pdf,
# not "ve saved the summary as lease.pdf" (a spaced pattern starts mid-word
# and puts the worker's own sentence inside the honest line)
_FILENAME = re.compile(
    r"(?i)(?<![\w.-])([A-Za-z0-9][\w-]{0,40}"
    r"\.(?:pdf|docx|xlsx|pptx|csv|txt|md|png|jpe?g|zip))\b")

# what was not found, per class, in his terms
_TRUTH = {
    "file": ("No file came out of this run, so nothing is attached."),
    "send": ("Nothing was sent: this run has no record of a message going "
             "out."),
    "store": ("That was not saved: this run has no record of a write to the "
              "store."),
    "verify": ("I did not check that: this run has no record of a step that "
               "read anything."),
}

_UNCHECKED = ("That claim could not be checked against this run's record, "
              "so I am not repeating it as fact.")


def _sentences(body: str) -> list:
    parts = re.split(r"(?<=[.!?])\s+|\n{2,}", str(body or ""))
    return [p for p in parts if p.strip()]


# the send verbs carry the claim on their own: "I have emailed Ana the
# summary" names no mail word, and it is still a claim that a message went
_SEND_VERB = re.compile(
    r"(?i)\b(?:sent|emailed|e-mailed|mailed|messaged|texted|forwarded|"
    r"replied|invited)\b")


# A CHAT REFERENCE IS NOT AN OUTBOUND SEND (12-18). "The key line I sent at
# 12:19" is true because he received it in this conversation, and the audit
# table knows nothing about the conversation - checking it there rewrote 20 of
# 27 true sentences in his real history to "Nothing was sent". The
# discriminator is the RECIPIENT SLOT of the send verb: a third party in it
# makes it outbound, and naming him, nobody, or a time leaves it a chat
# reference. Two shapes in the corpus keep this honest: "The build agent is
# still waiting on the code I sent" names a third party as the SUBJECT and is
# still a chat reference, and "I already sent the Tailscale key vault link"
# puts a product name in the slot - so a capitalized name counts only when it
# stands on its own, not when it modifies a lowercase noun.
_SENDV = r"(?:sent|emailed|e-mailed|mailed|messaged|texted|forwarded|replied|invited|send|sending)"
_RECIPIENT_WORD = re.compile(
    r"(?i)\b" + _SENDV + r"\s+(?:(?:it|them|all three|those|these)\s+)?"
    r"(?:to\s+)?(?:the\s+)?"
    r"(?:(?:app\s+)?author|builder|agents?|ana|ins|team|client|customer|"
    r"vendor)\b")
_RECIPIENT_TO_THE = re.compile(
    r"(?i)\b" + _SENDV + r"\b[^.!?]{0,40}?\bto\s+the\s+"
    r"(?:(?:app\s+)?author|builder|agents?|team|client|customer|vendor)\b")
_RECIPIENT_NAME = re.compile(
    r"\b" + _SENDV + r"\s+(?:(?:it|them|all three|those|these)\s+)?"
    r"(?:to\s+)?(?:the\s+)?[A-Z][a-z]+(?=\s+(?:the|a|an)\b|[,.;:!?]|$)")


_RECIPIENT_TO_NAME = re.compile(r"\bto\s+[A-Z][a-z]+\b")


def _outbound_send(sentence: str) -> bool:
    return bool(_RECIPIENT_WORD.search(sentence)
                or _RECIPIENT_TO_THE.search(sentence)
                or _RECIPIENT_NAME.search(sentence)
                or _RECIPIENT_TO_NAME.search(sentence))


# THE STORE CLASS NEEDS ITS OWN VERB (12-18). It used to fire on the object
# alone, so "The ranking I just sent is the skill vs skill result" was read as
# an unbacked save and rewritten - a sentence that never mentioned saving. The
# object says what the sentence is about; the verb says it claims a write.
_STORE_VERB = re.compile(
    r"(?i)\b(?:saved|stored|remembered|recorded|logged|noted|added|updated|"
    r"kept|wrote|written|created)\b")


def _claims_in(sentence: str) -> list:
    """Which classes this sentence claims it performed, in a stable order."""
    text = sentence.strip()
    if not text or text.endswith("?"):
        return []
    if not (_PAST.search(text) or _STATE.search(text) or _VERIFY.search(text)):
        return []
    if _NEGATED.search(text):
        return []
    # a file name is not a memory note: the objects are read with the file
    # names blanked out, so "saved as notes.md" is a file, not a store write
    probe = _FILENAME.sub(" ", text)
    kinds = []
    if _SEND_VERB.search(text):
        kinds.append("send" if _outbound_send(text) else "chat_send")
    if _FILENAME.search(text) or _OBJECT["file"].search(probe):
        kinds.append("file")
    if _OBJECT["store"].search(probe) and _STORE_VERB.search(text):
        kinds.append("store")
    if _VERIFY.search(probe):
        kinds.append("verify")
    return kinds


def claims(body: str) -> list:
    """[(kind, sentence)] for every claim in the text."""
    out = []
    for sentence in _sentences(body):
        for kind in _claims_in(sentence):
            out.append((kind, sentence.strip()))
    return out


def _named_files(sentence: str) -> list:
    names = []
    for m in _FILENAME.finditer(sentence or ""):
        name = os.path.basename(m.group(1).strip().strip(".,;:'\"()"))
        if name and name not in names:
            names.append(name)
    return names[:3]


def _file_backed(sentence: str, files, data_dir: str) -> bool:
    """A file exists: the run delivered one, or the name it uses is on disk.

    A sentence that names a file is backed by that file, not by any file: a
    run that delivered summary.txt does not back "here is notes.md". A
    sentence that names no file is backed by the run having delivered one.
    """
    have = {os.path.basename(str(f)) for f in (files or [])}
    named = _named_files(sentence)
    if not named:
        return bool(have)
    if any(n in have for n in named):
        return True
    for name in named:
        if name in have:
            return True
        try:
            if data_dir and os.path.exists(os.path.join(str(data_dir), name)):
                return True
        except OSError:
            continue
    return False


def _backed(kind: str, sentence: str, acts: set, files,
            data_dir: str, channels=()) -> bool:
    if kind == "file":
        return _file_backed(sentence, files, data_dir)
    if kind == "send":
        if not (set(acts) & SEND_ACTS):
            return False
        return channel_backs(sentence, channels)
    if kind == "store":
        return bool(set(acts) & STORE_ACTS)
    if kind == "verify":
        return bool(set(acts) & READ_ACTS)
    return True


def _truth(kind: str, sentence: str) -> str:
    line = _TRUTH.get(kind, "")
    if kind == "file":
        names = _named_files(sentence)
        if names:
            return f"{names[0]} was not found: " + line[0].lower() + line[1:]
    return line


def _drop_sentences(body: str, drop: set) -> str:
    """The body with the named sentences removed, line endings kept.

    The sentences come from _sentences, which splits on a blank line as well
    as on a full stop, so one of them can span several lines. A line that is
    wholly inside a dropped sentence goes; a line that holds a dropped
    sentence beside others keeps its survivors, joined as the line was.
    """
    if not drop:
        return body
    inner = set()
    for s in drop:
        for ln in s.split("\n"):
            if ln.strip():
                inner.add(ln.strip())
    out = []
    for line in str(body or "").split("\n"):
        if not line.strip():
            out.append(line)
            continue
        if line.strip() in inner:
            out.append("")
            continue
        parts = [p for p in re.split(r"(?<=[.!?])\s+", line) if p.strip()]
        kept = [p for p in parts if p.strip() not in inner]
        out.append(line if len(kept) == len(parts) else " ".join(kept))
    return "\n".join(out)


def worker_result(text: str, *, acts, files=(), data_dir: str = "",
                  recorded: bool = True, only=None, channels=()) -> tuple:
    """(text, dropped_kinds, emptied) for a worker's result line.

    `acts` are the tool names the run's audit rows record as having
    succeeded; `files` are the files the run produced; `recorded` says that
    record could be read at all. With no readable record there is nothing to
    check, so the words are left exactly as the worker wrote them - a broken
    lookup is not a verdict about the worker.

    `only` limits the check to those claim kinds. The front's own sentences
    are checked with it: a file claim needs the run's file list, which the
    front's record does not carry, and a kind a caller cannot back is a kind
    it must not judge.
    """
    body = str(text or "")
    if not body.strip() or not recorded:
        return body, [], False
    try:
        keep, owed, dropped, dropped_sents = [], [], [], []
        for sentence in _sentences(body):
            kinds = _claims_in(sentence)
            bad = [k for k in kinds
                   if (only is None or k in only)
                   and not _backed(k, sentence, acts, files, data_dir,
                                   channels)]
            if not bad:
                keep.append(sentence)
                continue
            dropped.extend(bad)
            dropped_sents.append(sentence)
            for kind in bad:
                line = _truth(kind, sentence)
                if line and line not in owed:
                    owed.append(line)
        if not dropped:
            return body, [], False
        # A CLAIM IS EDITED OUT OF THE ANSWER, NOT FLATTENED INTO IT (main
        # 12-19). Joining the survivors with single spaces turned every
        # newline in the worker's report into a space: a list of three
        # colours, one per line, arrived as one sentence, and the person who
        # asked for a list got prose. The walk is per line and the lines stay
        # where they were; only the sentences that claimed are removed.
        rest = _drop_sentences(body, set(dropped_sents)).strip()
        out = (rest + "\n\n" + " ".join(owed)).strip() if rest \
            else " ".join(owed)
        return out, sorted(set(dropped)), not rest
    except Exception:
        # an error is not a pass: the claiming sentences come out and the
        # line says so, rather than leaving the claim standing unexamined
        try:
            keep = [s for s in _sentences(body) if not _claims_in(s)]
        except Exception:
            keep = []
        rest = " ".join(p.strip() for p in keep).strip()
        return ((rest + "\n\n" + _UNCHECKED).strip() if rest else _UNCHECKED,
                ["unchecked"], not rest)
