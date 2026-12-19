"""The day fold: one day summarised, with its sources named (row 111).

The rule this module exists to keep: A ROLLUP THAT LOSES THE ORIGINAL DAY IS
WORSE THAN NO ROLLUP. So a fold is derived and never destructive - it reads
the day's messages, writes one row in `memory_periods`, and touches nothing
else. The day stays in `messages` where it always was, and the rollup carries
the ids it read plus a hash of those rows, so "what did he actually say" is
one join away and a bad fold is reversible by deleting one row.

Two rules taken from the peer's code rather than adapted:

- THE CEILING IS CHECKED BEFORE THE CALL, with a conservative pre-call
  estimate, and a raise is capped. A limit checked after the spend is a
  report, not a limit. (Iva scripts/memory/night-call.ts: `ceiling.calls`,
  `ceiling.inputTokens`, NIGHT_MAX per key, a per-process raise allowance.)
  The limit starts at CALLS/INPUT_TOKENS, a raise lifts it to
  MAX_CALLS/MAX_INPUT_TOKENS for the rest of the night, and a raise is only
  taken when the call in front of it fits under that ceiling: a call larger
  than the ceiling is refused rather than allowed through by a raise.
- UNKNOWN USAGE CLOSES THE GATE. Our free providers are exactly the ones that
  sometimes return no usage, so a night that keeps calling after an
  unreported response is spending blind on the account that can least afford
  it. Fail closed, with a typed error. (Same file: `ceiling.unknownUsage`
  makes the next call throw NightCeilingError.)

The hash-and-replace rule is Iva's too, and it lives in their code at
scripts/memory/night-periods.ts, not only in prose: a period file carries
`input_hash` and `body_hash` in frontmatter, it is rebuilt when the computed
input hash differs from the stored one, and a file the owner edited is left
alone. We do the same with one row instead of a file: if the day's rows hash
differently between the read and the write, the fold is refused and says so
rather than writing a summary of a day that no longer exists.
"""
from __future__ import annotations

import hashlib
import json
import time

#: the night's soft limits, and the ceilings they may be raised to
CALLS = 8
INPUT_TOKENS = 60_000
MAX_CALLS = 24
MAX_INPUT_TOKENS = 240_000
#: how many times one night may raise its own limit. THE SECOND IS
#: UNREACHABLE BY CONSTRUCTION TODAY (review, 12-19): the first raise lifts
#: the limit to the ceiling, so a night that hits it again is refused there
#: rather than raising a second time. Two are allowed in case the ceiling
#: ever becomes a step rather than a top; until then this is a count of one.
RAISES = 2


class NightCeiling(Exception):
    """The night stopped before spending: the limit is the safety."""


class UnknownUsage(Exception):
    """The provider did not say what a call cost, so the night stops."""


def estimate_tokens(text: str) -> int:
    """Conservative, and before the call: UTF-8 bytes over three."""
    return max(1, len((text or "").encode("utf-8")) // 3)


def day_bounds(day: str, tz: str | None) -> tuple[float, float]:
    """Midnight to midnight in HIS zone for a YYYY-MM-DD."""
    from datetime import datetime, time as _t
    from zoneinfo import ZoneInfo
    try:
        zone = ZoneInfo(str(tz)) if tz else None
    except Exception:          # noqa: BLE001 - an unknown zone is the box's
        zone = None
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=zone)
    start = d.timestamp()
    return start, start + 86400


def input_hash(rows) -> str:
    """The day as it was read: ids, roles and text, in order."""
    h = hashlib.sha256()
    for r in rows:
        h.update(f"{r['id']}\x1f{r['role']}\x1f{r['content']}\n".encode())
    return h.hexdigest()[:32]


def _transcript(rows, cap: int = 12000) -> str:
    """The day, oldest first, capped by characters not messages so one huge
    paste cannot crowd out the rest of the day."""
    lines, used = [], 0
    for r in rows:
        who = "him" if r["role"] == "user" else "me"
        line = f"{who}: {str(r['content']).strip()}"
        if used + len(line) > cap:
            lines.append("... (the rest of the day is in the record)")
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


PROMPT = (
    "Summarise ONE day of a chat between an owner and his agent, for a "
    "rollup that will be read later instead of the whole day. Write only "
    "what happened in these messages. Keep every name, number, date, code "
    "and ID exactly as written. Keep his uncertainty: if he said might, "
    "maybe, I think or not sure, the claim keeps that word and is not "
    "written as fact. Keep a negation with what it forbids and a condition "
    "with what it qualifies. No next steps, to-dos or plans. Under 200 "
    "words, plain text."
)


async def fold_day(app, day: str | None = None) -> tuple[str, str]:
    """Fold one day. -> (status, note): folded | skipped | refused | failed.

    The order matters: gather, hash, ask, re-hash, write. The re-hash is what
    makes a fold honest when he sends another message while the model is
    thinking - the summary would be of a day that has already changed.
    """
    tz = getattr(app.cfg, "timezone", None)
    if day is None:
        now = app._local_now() if hasattr(app, "_local_now") else None
        from datetime import datetime, timedelta
        d = (now or datetime.now()).date() - timedelta(days=1)
        day = d.strftime("%Y-%m-%d")
    from .agent import CHAT_SESSION
    start, end = day_bounds(day, tz)
    rows = app.store.memory_day_rows(start, end, CHAT_SESSION)
    if not rows:
        return "skipped", f"nothing was said on {day}"
    digest = input_hash(rows)
    existing = app.store.memory_period_get("day", day)
    if existing is not None and existing["input_hash"] == digest:
        return "skipped", f"{day} is already folded and the day has not changed"
    text = _transcript(rows)
    body, spent = await _ask(app, PROMPT, text, day)
    if not body:
        return "failed", f"the model answered nothing for {day}"
    body = _guarded(body, text)
    if input_hash(app.store.memory_day_rows(start, end, CHAT_SESSION)) != digest:
        return ("refused",
                f"{day} changed while it was being folded, so nothing was "
                "written; the day is intact and the next night will fold it")
    app.store.memory_period_put("day", day, body, [r["id"] for r in rows],
                                digest, tokens=spent,
                                model=getattr(app.cfg, "model", "") or "")
    return "folded", f"{day}: {len(rows)} messages, {spent} tokens"


def _guarded(body: str, source: str) -> str:
    """The same guards chat folding uses, so a day summary and a chat summary
    agree about how doubt and numbers are written."""
    from . import summ
    out = summ.strip_plans(body or "")
    out = summ.normalise_unverified(out)
    lost = summ.enforce_verbatim(out, [source], cap=20)
    return lost or out


async def _ask(app, prompt: str, text: str, label: str) -> tuple[str, int]:
    """One call, with the ceiling checked BEFORE it and unknown usage
    closing the gate. -> (content, tokens spent)."""
    gate = getattr(app, "_night_gate", None)
    if gate is None:
        gate = {"calls": 0, "tokens": 0, "raises": 0, "unknown": False}
        app._night_gate = gate
    if gate["unknown"]:
        raise UnknownUsage("the provider did not report usage, so the night "
                           "stopped rather than spend blind")
    est = estimate_tokens(prompt) + estimate_tokens(text)
    # THE LIMIT IS THE SOFT ONE UNTIL A RAISE LIFTS IT, AND THEN IT IS THE
    # CEILING (main 12-19): a raise used to lift the limit and put nothing in
    # its place, so MAX_CALLS and MAX_INPUT_TOKENS were named and never read
    # and a raised night could ask for a call of any size at all. A raise is
    # taken only when the call fits under the ceiling; a call that would not
    # is refused without spending the raise on it.
    limits = gate.get("limits") or {"calls": CALLS, "tokens": INPUT_TOKENS}
    raised = limits["calls"] > CALLS or limits["tokens"] > INPUT_TOKENS
    over = (gate["calls"] + 1 > limits["calls"]
            or gate["tokens"] + est > limits["tokens"])
    if over and gate["raises"] < RAISES:
        if (gate["calls"] + 1 <= MAX_CALLS
                and gate["tokens"] + est <= MAX_INPUT_TOKENS):
            gate["raises"] += 1
            limits = {"calls": MAX_CALLS, "tokens": MAX_INPUT_TOKENS}
            gate["limits"] = limits
            raised = True
            over = False
    if over:
        # which number refused it: the soft limit, or the ceiling a raise
        # could not get past
        ceiling_refused = (gate["calls"] + 1 > MAX_CALLS
                           or gate["tokens"] + est > MAX_INPUT_TOKENS)
        where = "ceiling" if raised or ceiling_refused else "limit"
        caps = ({"calls": MAX_CALLS, "tokens": MAX_INPUT_TOKENS}
                if where == "ceiling" else limits)
        raise NightCeiling(
            f"the night hit its {where} before {label}: {gate['calls']} calls "
            f"and {gate['tokens']} input tokens spent, and this call would "
            f"add {est} (the {where} is {caps['calls']} calls, "
            f"{caps['tokens']} input tokens)")
    gate["calls"] += 1
    gate["tokens"] += est
    m = await app.llm.chat([{"role": "system", "content": prompt},
                            {"role": "user", "content": text}],
                           max_tokens=600, light=True, task="memory",
                           background=True)
    content = (m or {}).get("content") or ""
    usage = (m or {}).get("usage") or {}
    got = usage.get("input_tokens") or usage.get("prompt_tokens")
    if not got:
        # FAIL CLOSED: no usage means we cannot say what this cost, and the
        # account that cannot afford a blind spend is his free one.
        gate["unknown"] = True
        raise UnknownUsage("the provider returned no usage for this call")
    gate["tokens"] += int(got) - est
    return content, int(got)



WEEK_PROMPT = (
    "Summarise ONE week of a chat between an owner and his agent, from that "
    "week's day summaries, for a rollup that will be read later instead of "
    "the days. Write only what happened. Keep every name, number, date, code "
    "and ID exactly as written. Keep his uncertainty: might, maybe, I think, "
    "not sure stay in the claim. Keep a negation with what it forbids and a "
    "condition with what it qualifies. No next steps, to-dos or plans. Under "
    "250 words, plain text."
)


def week_days(day: str) -> list:
    """The seven days of the ISO week `day` falls in, Monday first."""
    from datetime import datetime, timedelta
    d = datetime.strptime(day, "%Y-%m-%d").date()
    mon = d - timedelta(days=d.weekday())
    return [(mon + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]


async def fold_week(app, day: str | None = None) -> tuple[str, str]:
    """Fold one week from its day folds. -> (status, note).

    Row 111's gap: the day layer exists and a long history needs the layer
    above it, or every question about last month is answered by re-reading
    thirty transcripts. Built on the day folds rather than on raw messages,
    so the week inherits their citations and cannot drift from them: if no
    day in the week was folded, the week is skipped rather than invented.

    The same three rules as the day fold, for the same reasons: the source is
    hashed before and after the call (a week that changed while it was being
    folded is refused, not written), a fold is derived and never destructive
    (the day rows stay exactly where they were), and the ceiling is checked
    before the spend by _ask.
    """
    if day is None:
        from datetime import datetime, timedelta
        now = app._local_now() if hasattr(app, "_local_now") else None
        d = (now or datetime.now()).date() - timedelta(days=1)
        day = d.strftime("%Y-%m-%d")
    days = week_days(day)
    folded = []
    for k in days:
        row = app.store.memory_period_get("day", k)
        if row is not None and (row["body"] or "").strip():
            folded.append((k, row))
    if not folded:
        return "skipped", f"no day in the week of {day} was folded"
    parts = [f"{k}: {row['body']}" for k, row in folded]
    text = "\n\n".join(parts)
    digest = hashlib.sha256(
        "\n".join(f"{k}\x1f{row['body']}" for k, row in folded)
        .encode()).hexdigest()[:32]
    key = days[0]
    existing = app.store.memory_period_get("week", key)
    if existing is not None and existing["input_hash"] == digest:
        return "skipped", f"the week of {key} is already folded and unchanged"
    body, spent = await _ask(app, WEEK_PROMPT, text, key)
    if not body:
        return "failed", f"the model answered nothing for the week of {key}"
    body = _guarded(body, text)
    now_digest = hashlib.sha256(
        "\n".join(f"{k}\x1f{(app.store.memory_period_get('day', k) or {'body': ''})['body']}"
                  for k, _row in folded).encode()).hexdigest()[:32]
    if now_digest != digest:
        return ("refused",
                f"the week of {key} changed while it was being folded, so "
                "nothing was written; the days are intact")
    app.store.memory_period_put("week", key, body,
                                [row["id"] for _k, row in folded],
                                digest, tokens=spent,
                                model=getattr(app.cfg, "model", "") or "")
    return "folded", f"week of {key}: {len(folded)} days, {spent} tokens"

async def night_fold(app) -> None:
    """The night's one fold, called from the nightly pass. It never raises:
    a fold that fails says one line and housekeeping carries on."""
    try:
        status, note = await fold_day(app)
        app.trace("day_fold", status=status, note=note[:160])
        if status in ("refused", "failed"):
            await app._say(f"Memory fold: {note}.")
        # the layer above the day, from the days that are now folded
        wstatus, wnote = await fold_week(app)
        app.trace("week_fold", status=wstatus, note=wnote[:160])
    except (NightCeiling, UnknownUsage) as e:
        app.trace("day_fold_limited", reason=str(e)[:160])
        await app._say(f"Memory fold stopped: {e}.")
    except Exception as e:      # noqa: BLE001 - housekeeping must not die
        app.trace("day_fold_error", err=type(e).__name__)
