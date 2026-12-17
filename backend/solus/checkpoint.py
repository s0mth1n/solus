"""The continuity checkpoint a killed worker resumes from.

A structure whose fields can be checked, not a blob the resume path hopes is
well formed. Ported from tinyfatco/troublemaker (MIT), `src/handoff-compaction.ts`
(`StructuredHandoff`, `extractStructuredHandoff`, `readHandoffJournal`) and
`docs/handoff-compaction.md`, read at commit
94224534912eea9b47b86f3ad55e8f9d26d7f1f2. What those files share is the shape
copied here: a version, every field the resume depends on, a bounded
string/array rule per field, and a reader that returns null rather than a
half-parsed object. troublemaker's rule for a checkpoint that fails its own
schema is that the original context is preserved and the run fails explicitly;
here the same rule means a worker whose saved state does not check out stops
and says so instead of resuming on a guess.

The field troublemaker does not need, because it never resumes a task after a
process crash, is `inflight`: the outbound calls the saved tree carries with no
result. It is a field rather than a sentence rebuilt at resume so that it can
be checked against the tree it describes. A checkpoint that says no call was
in flight while its own messages hold an unanswered mail_send is corrupt, and
corrupt stops the run - which is the whole point, because a second mail_send is
a second message to a real person.
"""
import json
import time

VERSION = 1

# Bounds, in the spirit of troublemaker's MAX_HANDOFF_* limits: every field
# has one, so "the checkpoint is valid" is a decidable question.
MAX_MESSAGES = 4000
MAX_TOOL_CALLS = 64
MAX_CONTENT = 4000
MAX_ID = 128
MAX_NAME = 64
MAX_PARTS = 64
ROLES = ("system", "user", "assistant", "tool")

# TOOLS WHOSE CALL REACHES SOMEONE ELSE OR COMMITS SOMETHING. A checkpoint can
# be written between issuing one of these and hearing its result, so a resumed
# run must be told the call may already have happened rather than replaying it.
OUTBOUND_TOOLS = frozenset({"mail_send", "send_person", "speak",
                            "schedule_task", "set_reminder",
                            "manage_schedule"})


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _bounded(value, limit: int = MAX_ID) -> bool:
    return isinstance(value, str) and len(value) <= limit


def _content_ok(value) -> bool:
    """A message body is text, nothing, or the parts list a vision turn
    carries. Parts are not read here: only their shape is bounded."""
    if value is None or isinstance(value, str):
        return value is None or len(value) <= MAX_CONTENT
    if isinstance(value, list):
        return (len(value) <= MAX_PARTS
                and all(isinstance(x, (str, dict)) for x in value))
    return False


def inflight_of(msgs: list) -> list:
    """The outbound calls in this tree that were issued and never answered.

    Read before any sanitising, because _sanitize_tool_pairs drops an
    unanswered call, and the dropped one is exactly the call that may have
    reached someone.
    """
    answered = {m.get("tool_call_id") for m in msgs
                if isinstance(m, dict) and m.get("role") == "tool"}
    out = []
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        for c in m.get("tool_calls") or []:
            if not isinstance(c, dict):
                continue
            name = ((c.get("function") or {}).get("name") or "")
            if c.get("id") not in answered and name in OUTBOUND_TOOLS:
                out.append(name)
    return sorted(set(out))


def build(task_id: int, msgs: list, step: int = 0,
          written_at: float | None = None) -> dict:
    """The checkpoint written to the store: the tree, bounded, plus the
    fields the resume reads and the checker can hold to."""
    slim = []
    for m in msgs:
        m2 = dict(m)
        c = m2.get("content")
        if isinstance(c, str) and len(c) > MAX_CONTENT:
            m2["content"] = c[:MAX_CONTENT]
        slim.append(m2)
    return {"version": VERSION,
            "task_id": int(task_id),
            "step": int(step or 0),
            "written_at": (time.time() if written_at is None
                           else float(written_at)),
            "inflight": inflight_of(slim),
            "messages": slim}


def check(raw, task_id: int) -> tuple:
    """(checkpoint, "") when the saved state checks out, (None, why) when it
    does not. Every reason is written to be read by someone debugging a
    stopped task."""
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, "the saved state is not text"
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            return None, "the saved state is not JSON"
    else:
        value = raw
    if not isinstance(value, dict):
        # the shape every checkpoint written before this build had: a bare
        # list of messages, with no version, no task and no record of what
        # was in flight. Nothing in it can be checked, so it is refused
        # rather than trusted.
        return None, ("the saved state has no version and no fields, so "
                      "nothing in it can be checked")
    if not _is_int(value.get("version")) or value.get("version") != VERSION:
        return None, (f"the saved state is version {value.get('version')!r}; "
                      f"this build writes {VERSION}")
    tid = value.get("task_id")
    if not _is_int(tid):
        return None, "the saved state does not say which task it belongs to"
    if int(task_id) != tid:
        return None, (f"the saved state belongs to task {tid}, not "
                      f"{int(task_id)}")
    step = value.get("step")
    if not _is_int(step) or step < 0:
        return None, "the saved state does not say what step it reached"
    if not isinstance(value.get("written_at"), (int, float)) \
            or isinstance(value.get("written_at"), bool):
        return None, "the saved state does not say when it was written"
    msgs = value.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return None, "the saved state holds no messages"
    if len(msgs) > MAX_MESSAGES:
        return None, (f"the saved state holds {len(msgs)} messages, over the "
                      f"{MAX_MESSAGES} this build writes")
    calls = set()
    for i, m in enumerate(msgs):
        if not isinstance(m, dict):
            return None, f"message {i} is not a message"
        role = m.get("role")
        if role not in ROLES:
            return None, f"message {i} has role {role!r}"
        if not _content_ok(m.get("content")):
            return None, f"message {i} carries a body this build cannot check"
        tcs = m.get("tool_calls")
        if tcs is None:
            continue
        if not isinstance(tcs, list) or len(tcs) > MAX_TOOL_CALLS:
            return None, (f"message {i} carries more tool calls than this "
                          "build writes")
        for c in tcs:
            if not isinstance(c, dict) or not _bounded(c.get("id")):
                return None, f"message {i} has a tool call with no id"
            fn = c.get("function")
            if not isinstance(fn, dict) or not _bounded(fn.get("name"),
                                                        MAX_NAME):
                return None, f"message {i} has a tool call with no name"
            if not isinstance(fn.get("arguments"), str):
                return None, (f"message {i}'s call {c.get('id')} carries "
                              "arguments that are not text")
            calls.add(c.get("id"))
    for i, m in enumerate(msgs):
        if m.get("role") != "tool":
            continue
        tcid = m.get("tool_call_id")
        if not _bounded(tcid):
            return None, f"message {i} is a tool result with no call id"
        if tcid not in calls:
            return None, (f"a tool result answers call {tcid}, which is not "
                          "in the tree")
    inflight = value.get("inflight")
    if not isinstance(inflight, list) \
            or not all(_bounded(x, MAX_NAME) for x in inflight):
        return None, ("the saved state does not list the calls that were in "
                      "flight")
    declared = sorted(set(inflight))
    actual = inflight_of(msgs)
    if declared != actual:
        return None, ("the saved state says calls [%s] were in flight but "
                      "its own messages say [%s]"
                      % (", ".join(declared) or "none",
                         ", ".join(actual) or "none"))
    return value, ""


def refused_text(title: str) -> str:
    """What the owner reads when a checkpoint is refused. It says what
    happened, that nothing was replayed, and what he can do."""
    name = (title or "that task").strip()
    if len(name) > 50:
        name = name[:49] + "..."
    return (f'I couldn\'t pick "{name}" back up: its saved state did not '
            "check out, so I stopped it instead of guessing where it had got "
            "to. Nothing was replayed and nothing was sent twice. Say retry "
            "and I'll run it again from the top.")
