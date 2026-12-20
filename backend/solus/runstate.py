"""Facts a later turn of the same run must still see.

A tool context is created per worker turn, so anything kept on it dies at
the turn boundary. That produced REG-122 (a row refused as unattributable
because the url -> page-text map was gone) and REG-138 (a document refused
for having searched nothing in a run that had searched ten times). The fix
is not another keying at another call site: run-level facts get one object,
keyed by task, and the context holds a reference to it.

What belongs here, and nothing else: a fact a later turn must still see. The
turn's own configuration (brief, toolset, flags read from the message) stays
on the context, and so does the working set of one call. If a name is being
added because it is convenient, it is not run state.
"""

import json


class RunState:
    """Store-backed, task-keyed state for one run."""

    def __init__(self, store, task_id):
        self.store = store
        self.task_id = task_id
        self._cache = {}

    def _key(self, name: str) -> str:
        return f"run:{self.task_id}:{name}"

    def get(self, name: str, default=None):
        if name in self._cache:
            return self._cache[name]
        if self.store is None or not self.task_id:
            return default
        try:
            raw = self.store.kv_get(self._key(name))
        except Exception:
            return default
        if raw is None or raw == "":
            return default
        try:
            val = json.loads(raw)
        except (ValueError, TypeError):
            val = raw
        self._cache[name] = val
        return val

    def set(self, name: str, value) -> None:
        self._cache[name] = value
        if self.store is None or not self.task_id:
            return
        try:
            self.store.kv_set(self._key(name), json.dumps(value))
        except Exception:
            pass

    def bump(self, name: str, n: int = 1) -> int:
        try:
            cur = int(self.get(name, 0) or 0)
        except (TypeError, ValueError):
            cur = 0
        val = cur + n
        self.set(name, val)
        return val


def _key_for(app, store):
    """A stable identity for the per-app/per-store state.

    The store's own data dir when there is one; the object's address only
    when there is nothing stable to key on, which is the case this function
    exists to keep rare."""
    d = getattr(store, "path", None) or getattr(store, "dir", None) \
        or getattr(store, "data_dir", None)
    if not d and store is not None:
        d = getattr(getattr(store, "cfg", None), "data_dir", None)
    if d:
        import os
        return ("store", os.path.abspath(str(d)))
    if app is None and store is None:
        # NO IDENTITY IS NOT ONE SHARED IDENTITY (main 12-20). id(None) is a
        # constant, so every context with no app and no store - every front
        # turn's ctx (Agent._front_ctx is a bare namespace) and every bare
        # ctx in a test - got the SAME run state. A page fetched by any
        # earlier turn in the process then counted as this turn's evidence,
        # tools.weak_only read a fetch that never happened here, and the
        # weak-search gate did not fire: on CI,
        # test_front_answer_from_weak_search_is_replaced got a thin answer
        # delivered because a neighbour in the same worker had read a page.
        # A context with no identity gets its own state, held on the context
        # (the caller below makes it), which for a front turn means one turn.
        return None
    return ("addr", id(app if app is not None else store))


def for_ctx(ctx) -> RunState:
    """The run-state object for a context, made once per context.

    A context with no task yet - a front turn before anything is delegated -
    has no task id to key on, and a tool context is made per turn, so keying
    on the context itself gave the tool that produced the evidence and the
    guard that read it two different objects: the evidence existed and the
    reader was looking at a different store (live 12-10). While there is no
    task id, one object per app, or failing that per store.
    """
    if not getattr(ctx, "task_id", None):
        app = getattr(ctx, "app", None)
        store = getattr(ctx, "store", None)
        # KEYED BY THE STORE'S DATA DIR, NOT BY AN ADDRESS (12-11). id(app)
        # and id(store) are addresses: an object is freed, the next one is
        # built at the same address, and it inherits the previous run's
        # facts and even its store. This is the same carrier as rollup._mem
        # and it is fixed the same way - by a key that IS the thing.
        key = _key_for(app, store)
        if key is not None:
            st = _SHARED.get(key)
            if st is None:
                st = RunState(store, None)
                _SHARED[key] = st
            try:
                ctx.run = st
            except Exception:
                pass
            return st
    st = getattr(ctx, "run", None)
    if st is None:
        st = RunState(getattr(ctx, "store", None),
                      getattr(ctx, "task_id", None))
        try:
            ctx.run = st
        except Exception:
            pass
    elif getattr(st, "task_id", None) != getattr(ctx, "task_id", None):
        # the context was given a task after it was made
        st = RunState(getattr(ctx, "store", None),
                      getattr(ctx, "task_id", None))
        try:
            ctx.run = st
        except Exception:
            pass
    return st


_SHARED: dict = {}


def items(ctx, name: str) -> list:
    """A run-level list, from the one object that holds it."""
    st = for_ctx(ctx)
    got = st.get(name, None)
    return list(got) if isinstance(got, list) else []


def push(ctx, name: str, *values, cap: int = 400) -> list:
    """Append to a run-level list: one writer, so two turns cannot disagree."""
    st = for_ctx(ctx)
    cur = list(st.get(name, []) or [])
    cur.extend(values)
    if len(cur) > cap:
        cur = cur[-cap:]
    st.set(name, cur)
    return cur
