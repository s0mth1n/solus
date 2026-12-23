"""Token and cost accounting, per day, provider and task, plus a daily
budget cap.

Every successful model call is recorded (tokens in/out, calls, cost per
million tokens). A price has three states, and they are not the same fact:
PRICED, where the config names it or the catalog (stick/pricing.py) does;
FREE BY CONFIG, where the provider sets `price_from_catalog: false` and its
0 is the price the owner chose; and UNKNOWN, where nothing knows the rate, so
the call is recorded unpriced and a USD cap cannot see it. Only the third is
reported as unpriced. The cap is a daily limit in USD and/or tokens, set with
POST /v1/usage/budget.
Once today's total reaches it, work the owner did not start (background
jobs, scheduled and heartbeat tasks) is paused; the owner's own chat and the
tasks started from their messages keep running. 0 means no cap.

The cap is checked before each model call, not during one: calls already
in flight when it is hit still finish, and other tasks that started just
before can each add one more call, so spend can overshoot by a few calls.
Calls whose price is UNKNOWN cost 0 in the total, so a USD cap does not
see them; use a token cap there. A route the owner has marked free is not
that case: it is priced at zero, deliberately, and is never reported as
unknown."""
import contextvars
import json
import math
import time

from . import pricing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# (task_id or None, owner_initiated) of the work making the model call
CTX: contextvars.ContextVar = contextvars.ContextVar(
    "usage_ctx", default=(None, True))


TZ = None           # set from config.timezone by the agent
KEEP_DAYS = 90


def configure(tz_name) -> None:
    global TZ
    try:
        TZ = ZoneInfo(tz_name) if tz_name else None
    except Exception:
        TZ = None


def today(offset_days: int = 0) -> str:
    d = datetime.now(TZ) - timedelta(days=offset_days)
    return d.strftime("%Y-%m-%d")


def rates_of(provider) -> "pricing.Rates":
    """What this call costs per million tokens, from the config or the
    catalog (row 86, ported from zeroclaw's `merge_config_and_live_rates`).

    Config wins per dimension; the catalog fills only what the config left
    out. Before this, a free endpoint nobody had hand-priced cost 0 and the
    USD cap could not see it at all.
    """
    return pricing.resolved(provider)


def cost_of(provider, prompt: int, completion: int) -> float:
    r = rates_of(provider)
    pi = float(r.input or 0)
    po = float(r.output or 0)
    return (prompt * pi + completion * po) / 1_000_000


def record(store, provider, prompt: int, completion: int,
           task_id=None, owner: bool = True, estimated: bool = False) -> None:
    cost = cost_of(provider, prompt, completion)
    # UNPRICED IS PER DIMENSION, NOT PER CALL (row 86): a route that prices
    # input and not output leaves half the spend invisible, and a flag that
    # only looked at "any price set" called that call priced. The row still
    # stores one number per call, so it says 1 when any dimension carrying
    # tokens had no rate.
    _r = rates_of(provider)
    unpriced = 1 if ((prompt and _r.input is None)
                     or (completion and _r.output is None)) else 0
    store.db.execute(
        "INSERT INTO usage(day, provider, task_id, owner, calls, prompt, "
        "completion, cost, unpriced, estimated) VALUES (?,?,?,?,1,?,?,?,?,?) "
        "ON CONFLICT(day, provider, task_id, owner) DO UPDATE SET "
        "calls=calls+1, prompt=prompt+excluded.prompt, "
        "completion=completion+excluded.completion, cost=cost+excluded.cost, "
        "unpriced=unpriced+excluded.unpriced, "
        "estimated=estimated+excluded.estimated",
        (today(), provider.name, task_id if task_id else 0,
         1 if owner else 0, int(prompt), int(completion), cost, unpriced,
         1 if estimated else 0))
    if store.kv_get("usage_pruned", "") != today():
        store.db.execute("DELETE FROM usage WHERE day < ?",
                         (today(KEEP_DAYS),))
        store.kv_set("usage_pruned", today())
    store.db.commit()


def estimate_tokens(text: str) -> int:
    return max(1, len(text or "") // 4)


def _finite(v, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) \
            or not math.isfinite(v) or v < 0 or v > 1e12:
        raise ValueError(f"{name} must be a finite number, 0 or more")
    return v


def get_budget(store) -> dict:
    try:
        b = json.loads(store.kv_get("usage_budget", "") or "{}")
    except ValueError:
        b = {}
    return {"usd": float(b.get("usd") or 0), "tokens": int(b.get("tokens") or 0)}


def set_budget(store, usd=None, tokens=None) -> dict:
    b = get_budget(store)
    for k, v, cast in (("usd", usd, float), ("tokens", tokens, int)):
        if v is None:
            continue
        b[k] = cast(_finite(v, k))
    store.kv_set("usage_budget", json.dumps(b))
    return b


def day_total(store, day: str | None = None) -> dict:
    r = store.db.execute(
        "SELECT COALESCE(SUM(calls),0) c, COALESCE(SUM(prompt),0) p, "
        "COALESCE(SUM(completion),0) o, COALESCE(SUM(cost),0) usd "
        "FROM usage WHERE day = ?", (day or today(),)).fetchone()
    return {"calls": r["c"], "prompt": r["p"], "completion": r["o"],
            "tokens": r["p"] + r["o"], "cost": round(r["usd"], 6)}


def over_budget(store) -> bool:
    b = get_budget(store)
    if not (b["usd"] or b["tokens"]):
        return False
    t = day_total(store)
    return bool((b["usd"] and t["cost"] >= b["usd"])
                or (b["tokens"] and t["tokens"] >= b["tokens"]))


def paused_for(store, owner: bool) -> bool:
    """True when this work must not run: the cap is hit and the owner did
    not start it."""
    return (not owner) and over_budget(store)


def fraction(store) -> float:
    """How much of the daily cap is used (0 when there is no cap)."""
    b = get_budget(store)
    t = day_total(store)
    r = [0.0]
    if b["usd"]:
        r.append(t["cost"] / b["usd"])
    if b["tokens"]:
        r.append(t["tokens"] / b["tokens"])
    return max(r)


def pending_notices(store) -> list:
    """Notices not yet sent today: "80" at 80% of the cap, "cap" at the
    cap. Each goes out once per day."""
    f = fraction(store)
    try:
        d, _, got = (store.kv_get("usage_notified", "") or "").partition(":")
    except Exception:
        d, got = "", ""
    sent = set(got.split(",")) if d == today() else set()
    out = []
    if f >= 1.0 and "cap" not in sent:
        out.append("cap")
    elif 0.8 <= f < 1.0 and "80" not in sent:
        out.append("80")
    if out:
        sent.add(out[0])
        if out[0] == "cap":
            sent.add("80")          # no 80% notice after the cap one
        store.kv_set("usage_notified", f"{today()}:{','.join(sorted(sent))}")
    return out


def _rows(store, sql: str, args=()) -> list:
    return [dict(r) for r in store.db.execute(sql, args).fetchall()]


def summary(store, days: int = 7) -> dict:
    days = max(1, min(int(days), 90))
    since = today(days - 1)
    cols = ("SUM(calls) calls, SUM(prompt) prompt, SUM(completion) completion,"
            " SUM(prompt)+SUM(completion) tokens, ROUND(SUM(cost),6) cost")
    by_day = _rows(store, f"SELECT day, {cols} FROM usage WHERE day >= ? "
                   "GROUP BY day ORDER BY day DESC", (since,))
    by_prov = _rows(store, f"SELECT provider, {cols} FROM usage "
                    "WHERE day >= ? GROUP BY provider ORDER BY tokens DESC",
                    (since,))
    by_task = _rows(store, f"SELECT u.task_id, t.title, {cols} FROM usage u "
                    "LEFT JOIN tasks t ON t.id = u.task_id "
                    "WHERE u.day >= ? AND u.task_id > 0 "
                    "GROUP BY u.task_id ORDER BY tokens DESC LIMIT 20",
                    (since,))
    b = get_budget(store)
    r = store.db.execute(
        "SELECT COALESCE(SUM(unpriced),0) u, COALESCE(SUM(estimated),0) e "
        "FROM usage WHERE day = ?", (today(),)).fetchone()
    unpriced = _rows(store, "SELECT DISTINCT provider FROM usage WHERE "
                     "day = ? AND unpriced > 0", (today(),))
    warnings = []
    if b["usd"] and r["u"]:
        names = ", ".join(x["provider"] for x in unpriced)
        warnings.append(
            f"The USD budget cannot count calls to unpriced providers "
            f"({names}); set price_in/price_out or use a token cap.")
    return {"days": days, "today": day_total(store), "budget": b,
            "unpriced_calls": r["u"], "estimated_calls": r["e"],
            "warnings": warnings,
            "paused": over_budget(store),
            "by_day": by_day, "by_provider": by_prov, "by_task": by_task}


# ---- survey 17: cap blindness warning and the weekly digest ----

def weekday() -> int:
    """0 = Monday ... 6 = Sunday, in the configured timezone."""
    return datetime.now(TZ).weekday()


def blind_providers(cfg) -> list:
    """Enabled, usable providers with no price anywhere: a USD cap cannot
    see them.

    "Anywhere" is the point (row 86): a provider the catalog prices is not
    blind even though nobody typed a price into the config, which is the
    difference the catalog was ported to make.
    """
    out = []
    for p in getattr(cfg, "providers", None) or []:
        usable = bool(getattr(p, "enabled", True)) and (
            getattr(p, "keyless", False) or p.api_key())
        if usable and not pricing.priced(p):
            out.append(p.name)
    return out


def free_by_config(cfg) -> list:
    """Enabled providers the owner has said cost nothing.

    A third state beside "priced" and "unknown": `price_from_catalog: false`
    means the 0 is his price, not a gap in what we know. Nothing may report
    these as unpriced - the cap is right to ignore them, and he is right that
    they are free, and a line that called them unknown would send him looking
    for a price that does not exist.
    """
    out = []
    for p in getattr(cfg, "providers", None) or []:
        if getattr(p, "price_from_catalog", True):
            continue
        if not (getattr(p, "price_in", 0) or getattr(p, "price_out", 0)):
            out.append(p.name)
    return out


def blind_warning(store, cfg) -> str:
    """One plain line when a USD cap is set and an enabled provider is
    unpriced; empty otherwise."""
    if not get_budget(store)["usd"]:
        return ""
    names = blind_providers(cfg)
    if not names:
        return ""
    return (f"Heads up: the USD cap can't see {', '.join(names)} (no price "
            "set), so that spend isn't counted. Set price_in/price_out for "
            "it, or add a token cap.")


def _span(store, start: str, end: str) -> dict:
    r = store.db.execute(
        "SELECT COALESCE(SUM(calls),0) c, COALESCE(SUM(prompt),0) p, "
        "COALESCE(SUM(completion),0) o, COALESCE(SUM(cost),0) usd, "
        "COALESCE(SUM(unpriced),0) u FROM usage WHERE day >= ? AND day <= ?",
        (start, end)).fetchone()
    return {"calls": r["c"], "prompt": r["p"], "completion": r["o"],
            "cost": r["usd"], "unpriced": r["u"]}


def weekly_digest(store) -> str:
    """Zero-LLM spend digest: the last 7 days vs the 7 before, with the
    top driver. Empty when both weeks are empty."""
    this = _span(store, today(6), today())
    last = _span(store, today(13), today(7))
    if not this["calls"] and not last["calls"]:
        return ""
    rows = _rows(store,
                 "SELECT provider, SUM(cost) cost, SUM(prompt+completion) "
                 "tokens FROM usage WHERE day >= ? GROUP BY provider "
                 "ORDER BY cost DESC, tokens DESC LIMIT 1", (today(6),))
    top = ""
    if rows:
        r = rows[0]
        top = (f" Top driver: {r['provider']} (${r['cost']:.2f})."
               if r["cost"] else
               f" Most used: {r['provider']} ({int(r['tokens']):,} tokens).")
    note = " USD leaves out unpriced providers." if this["unpriced"] else ""
    return (f"Weekly spend: {this['calls']} calls, {this['prompt']:,} tokens "
            f"in, {this['completion']:,} out, ${this['cost']:.2f} this week "
            f"vs ${last['cost']:.2f} last week.{top}{note}")


def report(store, cfg=None) -> str:
    """What `/usage` answers with: today against the cap, and what is left.

    Free tiers are what this box runs on, so "how much of today is gone" is a
    question he asks and the numbers are already in the store. No model call:
    this is a reading, not a turn.
    """
    t = day_total(store)
    b = get_budget(store)
    yesterday = day_total(store, today(-1))
    lines = [f"Today: {t['calls']} call(s), {t['tokens']} tokens"
             + (f", ${t['cost']:.4f}" if t["cost"] else "")]
    if b["usd"] or b["tokens"]:
        caps = []
        if b["usd"]:
            caps.append(f"${b['usd']:.2f}")
        if b["tokens"]:
            caps.append(f"{b['tokens']} tokens")
        pct = int(round(fraction(store) * 100))
        lines.append(f"Cap: {' / '.join(caps)}, {pct}% used"
                     + (", hit: work that is not his is paused"
                        if over_budget(store) else ""))
    else:
        lines.append("Cap: none set (nothing pauses on its own)")
    lines.append(f"Yesterday: {yesterday['calls']} call(s), "
                 f"{yesterday['tokens']} tokens")
    blind = blind_providers(cfg) if cfg is not None else []
    if blind:
        lines.append("No usage reported by: " + ", ".join(blind))
    # A FREE ROUTE IS NOT AN UNKNOWN ONE (12-17): `price_from_catalog: false`
    # is the owner's own price, so it is named as his choice rather than
    # left to read as "nobody knows what this costs".
    free = free_by_config(cfg) if cfg is not None else []
    if free:
        lines.append("Free by your config: " + ", ".join(free)
                     + " (counted at zero, not unknown)")
    return "\n".join(lines)
