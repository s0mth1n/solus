"""A job he teaches once, then runs by name.

WHAT THIS IS FOR (rows 80-130): he says a multi-step job once, names it, and
runs it later by name with an optional argument. Nothing in the tree stored
that: `schedule_task` freezes its prompt at creation, a skill is procedure text
the model READS rather than steps that run, and `delegate_task` is a single-use
subagent turn.

A RECIPE is a name, an argument spec, and an ordered list of tool steps stored
as JSON: [{"tool": "web_search", "args": {"query": "{arg} flights"}}, ...]. The
{arg} placeholder is substituted in every string value of a step's arguments
before it runs, so one recipe serves "run morning pune" and "run morning goa".

THE FAILURE RULE, stated once and applied everywhere: A STEP THAT FAILS STOPS
THE RUN THERE. The run is recorded as failed, the record names the step and the
reason, and the steps after it do not run. The alternative - carrying on and
reporting at the end - is how a half-done job reads as a done one.

Every step is a row in recipe_run_steps, so the record answers what ran, with
what, and what came back, rather than only whether the whole thing worked.
"""
from __future__ import annotations

import json
import re
import time

# a step result that starts with one of these is a refusal, not a result
_FAILURE_PREFIXES = ("error", "refused", "denied", "not scheduled",
                     "superseded", "not searched", "blocked")

_NAME = re.compile(r"^[a-z0-9][a-z0-9 _-]{0,40}$")


class RecipeError(Exception):
    """A recipe that cannot be saved or run, with the reason to say out loud."""


def _norm(name: str) -> str:
    return " ".join(str(name or "").strip().lower().split())


def save(store, name: str, steps: list, argument: str = "") -> dict:
    """Store a recipe. `steps` is [{"tool": ..., "args": {...}}, ...]."""
    name = _norm(name)
    if not _NAME.match(name or ""):
        raise RecipeError("a recipe needs a short name: letters, numbers, "
                          "spaces, dashes")
    clean = []
    for i, step in enumerate(steps or [], 1):
        tool = str((step or {}).get("tool") or "").strip()
        if not tool:
            raise RecipeError(f"step {i} names no tool")
        args = (step or {}).get("args") or {}
        if not isinstance(args, dict):
            raise RecipeError(f"step {i}'s arguments are not a mapping")
        clean.append({"tool": tool, "args": args})
    if not clean:
        raise RecipeError("a recipe needs at least one step")
    now = time.time()
    row = store.db.execute("SELECT name FROM recipes WHERE name=?",
                           (name,)).fetchone()
    store.db.execute(
        "INSERT INTO recipes(name, argument, steps, created, updated, uses,"
        " last_status) VALUES(?,?,?,?,?,0,'')"
        " ON CONFLICT(name) DO UPDATE SET argument=excluded.argument,"
        " steps=excluded.steps, updated=excluded.updated", 
        (name, str(argument or "").strip(), json.dumps(clean), now, now))
    store.db.commit()
    return {"name": name, "steps": len(clean), "replaced": bool(row)}


def get(store, name: str) -> dict | None:
    row = store.db.execute(
        "SELECT name, argument, steps, created, updated, uses, last_status"
        " FROM recipes WHERE name=?", (_norm(name),)).fetchone()
    if not row:
        return None
    try:
        steps = json.loads(row[2] or "[]")
    except ValueError:
        steps = []
    return {"name": row[0], "argument": row[1], "steps": steps,
            "created": row[3], "updated": row[4], "uses": row[5],
            "last_status": row[6]}


def listing(store) -> list[dict]:
    rows = store.db.execute(
        "SELECT name, argument, steps, uses, last_status FROM recipes"
        " ORDER BY name").fetchall()
    out = []
    for r in rows:
        try:
            n = len(json.loads(r[2] or "[]"))
        except ValueError:
            n = 0
        out.append({"name": r[0], "argument": r[1], "steps": n,
                    "uses": r[3], "last_status": r[4]})
    return out


def remove(store, name: str) -> bool:
    cur = store.db.execute("DELETE FROM recipes WHERE name=?", (_norm(name),))
    store.db.commit()
    return bool(cur.rowcount)


def substitute(args: dict, value: str) -> dict:
    """Every string value with {arg} in it, with the argument in its place.

    Only the placeholder is replaced: a step whose text happens to contain
    braces for another reason is left alone, because guessing there would
    rewrite a query nobody asked to change.
    """
    if not value:
        return dict(args or {})

    def one(v):
        if isinstance(v, str):
            return v.replace("{arg}", value)
        if isinstance(v, dict):
            return {k: one(x) for k, x in v.items()}
        if isinstance(v, list):
            return [one(x) for x in v]
        return v
    return one(dict(args or {}))


def _failed(out: str) -> bool:
    text = str(out or "").strip().lower()
    return any(text.startswith(p) for p in _FAILURE_PREFIXES)


async def run(app, name: str, argument: str = "") -> dict:
    """Run a recipe by name, one step at a time, recording each one.

    The rule: a step that fails stops the run there. The record names the step
    and the reason, and nothing after it runs.
    """
    from . import tools as _tools
    recipe = get(app.store, name)
    if not recipe:
        raise RecipeError(f"there is no recipe called {_norm(name)}")
    if recipe["argument"] and not str(argument or "").strip():
        raise RecipeError(f"'{recipe['name']}' needs an argument: "
                          f"{recipe['argument']}")
    started = time.time()
    cur = app.store.db.execute(
        "INSERT INTO recipe_runs(name, argument, status, started)"
        " VALUES(?,?,'running',?)",
        (recipe["name"], str(argument or ""), started))
    run_id = int(cur.lastrowid)
    app.store.db.commit()
    ctx = _tools.ToolContext(app.cfg, app.store)
    steps_out, status, error = [], "ok", ""
    for idx, step in enumerate(recipe["steps"], 1):
        args = substitute(step.get("args") or {}, str(argument or ""))
        t0 = time.time()
        app.store.db.execute(
            "INSERT INTO recipe_run_steps(run_id, idx, tool, args, status,"
            " started) VALUES(?,?,?,?,'running',?)",
            (run_id, idx, step["tool"], json.dumps(args), t0))
        app.store.db.commit()
        try:
            # A RECIPE IS HIS OWN SAVED LIST, not the model reaching
            # past its schema: internal, so the offer/door predicate
            # does not refuse a step he wrote himself (row 61).
            out = await _tools.run_tool(step["tool"], args, ctx,
                                        app=app, origin="internal")
            out = str(out or "")
            ok = not _failed(out)
        except Exception as e:                      # noqa: BLE001
            out, ok = f"error: {type(e).__name__}: {e}", False
        t1 = time.time()
        app.store.db.execute(
            "UPDATE recipe_run_steps SET status=?, output=?, ended=?"
            " WHERE run_id=? AND idx=?",
            ("ok" if ok else "failed", out[:4000], t1, run_id, idx))
        app.store.db.commit()
        steps_out.append({"idx": idx, "tool": step["tool"], "status":
                          "ok" if ok else "failed", "output": out[:400]})
        if not ok:
            # THE RULE: the run stops at the step that failed
            status, error = "failed", f"step {idx} ({step['tool']}): {out[:200]}"
            break
    app.store.db.execute(
        "UPDATE recipe_runs SET status=?, ended=?, error=? WHERE id=?",
        (status, time.time(), error, run_id))
    app.store.db.execute(
        "UPDATE recipes SET uses=uses+1, last_status=? WHERE name=?",
        (status, recipe["name"]))
    app.store.db.commit()
    return {"run_id": run_id, "name": recipe["name"], "status": status,
            "steps": steps_out, "error": error,
            "ran": len(steps_out), "of": len(recipe["steps"])}


def record(store, run_id: int) -> dict:
    """The per-step record of one run, as he would read it."""
    row = store.db.execute(
        "SELECT id, name, argument, status, started, ended, error"
        " FROM recipe_runs WHERE id=?", (int(run_id),)).fetchone()
    if not row:
        return {}
    steps = [dict(zip(("idx", "tool", "args", "status", "output"),
                      (r[0], r[1], r[2], r[3], r[4])))
             for r in store.db.execute(
                 "SELECT idx, tool, args, status, output FROM recipe_run_steps"
                 " WHERE run_id=? ORDER BY idx", (int(run_id),)).fetchall()]
    return {"id": row[0], "name": row[1], "argument": row[2],
            "status": row[3], "started": row[4], "ended": row[5],
            "error": row[6], "steps": steps}


def record_text(rec: dict) -> str:
    """The per-step record as he reads it: what ran, in order, and the result.

    A step's output is cut to its first line here: the record is for reading
    in the chat, and the whole of it is in the run row for anything longer.
    """
    if not rec:
        return "error: no such run"
    head = f"{rec['name']}"
    if rec.get("argument"):
        head += f" {rec['argument']}"
    if rec["status"] == "ok":
        head += f": {len(rec['steps'])} step(s), all done."
    else:
        head += f": stopped at {rec.get('error') or 'a failed step'}."
    out = [head]
    for st in rec["steps"]:
        first = (st.get("output") or "").strip().split("\n")[0][:200]
        out.append(f"{st['idx']}. {st['tool']} [{st['status']}] {first}")
    return "\n".join(out)


def line(result: dict) -> str:
    """One sentence for the chat: what ran, and where it stopped if it did."""
    name, status = result.get("name", ""), result.get("status", "")
    if status == "ok":
        return (f"{name} ran: {result.get('ran', 0)} of "
                f"{result.get('of', 0)} steps, all done.")
    return (f"{name} stopped at {result.get('error', 'a step that failed')}. "
            f"{result.get('ran', 0)} of {result.get('of', 0)} steps ran; "
            "the rest did not.")
