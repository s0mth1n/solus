"""Check a worker's claims against what the run actually did.

The acceptance verifier kept catching this class by hand: a worker reporting
"done" with no artifact behind it, or naming a file it never produced. The
result line is the front's to send, so the front checks it first, at the one
point where a finished run becomes something he reads (`Stick._deliver`).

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
# This list used to hold tool names, and the audit row's ok flag is
# "the result does not start with error/denied/no such/no task". So a tool
# whose own result says "Not sent: he said no to the card", or "accepted ...
# I cannot confirm it landed", or "refused: sending is his call" wrote a
# successful row - and the claim check then used that row to back "Sent it to
# Suresh". Adding `send_person` here would have made a denied card the
# evidence for the one sentence this whole path exists to stop, on the front
# lane where the reply is checked against the turn's own rows.
#
# `send_confirmed` is written by the send itself, only where the channel gave
# back the id that proves it has the words (tools._send_person). No other
# outcome writes it, so no other outcome can back the word "sent".
SEND_ACTS = frozenset({
    "send_confirmed",
    "mail_send", "message_send", "whatsapp_send", "reply_send",
    "telegram_send", "sms_send", "phone_send", "share_send",
})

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
    # THE BACKGROUND CLASS (#314). The phone's row said a lost job had
    # completed and named an output that was only the command string from the
    # brief, with "I verified" on top.
    "job": ("No background command of this run finished with a status I can "
            "read, so there is no output to report from one."),
}

_UNCHECKED = ("That claim could not be checked against this run's record, "
              "so I am not repeating it as fact.")

# THE BACKGROUND CLASS (#314): a sentence that speaks for a background
# command's result, and a sentence that names an output at all. The evidence
# for both is the job's own record and its log - never the command string in
# the brief, which is where the phone's invented output came from.
_JOB_REF = re.compile(r"(?i)(?:background\s+(?:task|command|job)|job\s*#\d)")
_JOB_DONE = re.compile(r"(?i)\b(?:ran|completed|finished|done|printed|"
                       r"output|returned|exited)\b")
_OUTPUT_SAID = re.compile(
    r"(?i)(?:its\s+output\s+is|the\s+output\s+is|output:|printed|"
    r"returned)\s*[`\"']([^`\"'\n]{1,200})[`\"']")


def _job_claim_bad(sentence: str, jobs) -> bool:
    """Does this sentence claim a background result the record does not hold?

    Three rules, and the distinctions matter (#314, main 12-20):
    - an output the sentence names must appear in a finished job's log;
    - a sentence that speaks for a job needs a job that finished with a
      status - a lost one has no outcome to report;
    - a command that genuinely printed nothing can still say it ran and
      exited 0: naming no output is not a claim about one.
    A run with no background jobs is not judged here at all: a foreground
    command's output is the tool result's business, not this record's.
    """
    rows = list(jobs or ())
    if not rows:
        return False
    done = [r for r in rows if r.get("status") == "finished"
            and r.get("exit_code") is not None]
    said = _OUTPUT_SAID.search(sentence or "")
    if said:
        text = said.group(1).strip()
        if text and not any(text in str(r.get("log_text") or "")
                            for r in done):
            return True
    # A JOB THAT WAS STARTED AND SAID TO BE RUNNING IS NOT A RESULT CLAIM:
    # only a sentence that says how it ENDED needs an ending to point at.
    if (_JOB_REF.search(sentence or "")
            and _JOB_DONE.search(sentence or "") and not done):
        return True
    return False


def _sentences(body: str) -> list:
    parts = re.split(r"(?<=[.!?])\s+|\n{2,}", str(body or ""))
    return [p for p in parts if p.strip()]


# the send verbs carry the claim on their own: "I have emailed Ana the
# summary" names no mail word, and it is still a claim that a message went
_SEND_VERB = re.compile(
    r"(?i)\b(?:sent|emailed|e-mailed|mailed|messaged|texted|forwarded|"
    r"replied|invited)\b")

# A SENTENCE THAT OPENS WITH THE VERB CLAIMS THE ACT TOO (12-20). Every gate
# above wants a subject - "I sent", "we have emailed" - and the shape a reply
# reaches for most when it reports a finished action carries none: "Sent it to
# Suresh on WhatsApp." went out to him with nothing sent, because the sentence
# never entered the claim scan at all. The lead is the same past tense the
# rest of this file reads, with the acknowledgements a reply may open with in
# front of it ("Done. Sent it ..."), and the class is still decided by the
# recipient slot below: "Sent from my phone" names no third party and stays a
# chat reference.
_LEAD_SEND = re.compile(
    r"(?i)^\s*(?:(?:ok(?:ay)?|done|and|also|then)\b[\s,.!:;-]*)*"
    r"(?:sent|emailed|e-mailed|mailed|messaged|texted|forwarded|replied|"
    r"invited)\b")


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
    if not (_PAST.search(text) or _STATE.search(text) or _VERIFY.search(text)
            or _LEAD_SEND.search(text)):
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
            data_dir: str) -> bool:
    if kind == "file":
        return _file_backed(sentence, files, data_dir)
    if kind == "send":
        return bool(set(acts) & SEND_ACTS)
    if kind == "store":
        return bool(set(acts) & STORE_ACTS)
    if kind == "verify":
        # THE VERIFY TOOL IS THE STEP THAT VERIFIES (#314): a sentence that
        # names it is backed by its own call, not only by some read. The
        # phone's row claimed a verify that was never made, and the claim sat
        # on a run whose record held no such call.
        return bool(set(acts) & (READ_ACTS | {"verify"}))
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
                  recorded: bool = True, only=None, jobs=None) -> tuple:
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
                   and not _backed(k, sentence, acts, files, data_dir)]
            # the background class is a run-level question, not a sentence
            # keyword: it needs the job rows (#314)
            if ((only is None or "job" in only)
                    and "job" not in bad
                    and _job_claim_bad(sentence, jobs)):
                bad.append("job")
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
