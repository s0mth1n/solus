"""Self-monitor: the box notices when it is unhealthy, and says so once.

Health answers "is this box well" when someone asks. Nothing watched it.
This does, on its own timer, and it speaks only when the answer *changes*:

    stick: the store will not open (DatabaseError: file is not a database) - run `solus-ctl doctor --fix`; if it stays broken, restore last week's backup from data/backups.

    stick: the store opens again. Nothing to do.

Rules, cheapest first, so a healthy box costs nothing:
  1. every check is local: the store, the data-dir lock, a socket to the app
     api port, disk free, the provider states the box already keeps, and the
     audit chain. No model call, and no network beyond a loopback connect
  2. a state change has to hold for CONFIRM ticks before it counts, so a
     flap (one bad read, then fine) says nothing
  3. one message per state change, per signal: `serve` signals (cannot serve
     at all) and the poller (it cannot hear him) go out immediately,
     `degraded` ones wait for quiet hours to end
  4. a check that cannot run is not healthy: an exception is `unknown`,
     which counts as bad, and says so
  5. recovery is said once too, so he knows it came back

State lives in kv, so a restart does not re-say what it already said.
"""
from __future__ import annotations

from .words import words

import json
import os
import shutil
import socket
import sqlite3
import time

KV_STATE = "selfmon_state"          # {signal: "ok"|"bad"|"unknown"}
KV_CONFIRM = "selfmon_confirm"      # {signal: [candidate, count]}
KV_PENDING = "selfmon_pending"      # [line, ...] held for quiet hours
KV_SENT = "selfmon_last_sent"       # {signal: ts} last message per signal
KV_DOWN_SINCE = "selfmon_providers_down_since"

CONFIRM = 2                 # ticks a change must hold before it counts
DISK_FAIL_MB = 50           # below this the box cannot keep working
DISK_WARN_MB = 200          # below this it soon will not
PROVIDERS_DOWN_MIN = 30     # minutes every provider may be unusable first
REPEAT_AFTER_S = 6 * 3600   # the same signal is not re-said inside this
POLL_STALE_S = 300          # a telegram long poll this old is not polling
# A DEAF POLLER IS A DEFECT, NOT A SLOW ONE (12-18). The poll client caps its
# own round trip at 45s and then backs off, so a poll older than this is a poll
# that is not completing at all. The number matches health.POLL_DEAF_S on
# purpose: health says the box is not ok at this age, and this is the thing
# that tells him. Checked on its own faster loop (agent._poller_watch_loop),
# because the full health pass is ten minutes apart and ten minutes of silence
# is exactly what went unnoticed tonight.
POLL_DEAF_S = 150

# HIS WORDS, NOT THE DIAGNOSTIC (12-18). He cannot act on "the bot has not
# polled for 20m"; he can act on being told he is not being heard. The
# diagnostic stays in the trace and in /status, where a reader who wants it
# looks.
POLLER_WORDS = ("I've stopped receiving your messages. The connection to "
                "Telegram isn't completing, so anything you send me now may "
                "not arrive. I'll tell you when it's back.")
POLLER_BACK = "Messages are reaching me again."

# the one thing to do, per signal
FIX = {
    "process": "restart it: `sudo systemctl restart solus`",
    "store": "run `solus-ctl doctor --fix`; if it stays broken, restore "
             "last week's backup from data/backups",
    "channel": "check the app api port and the bot token, then "
               "`sudo systemctl restart solus`",
    "disk": "free space under /var/lib/solus: `journalctl --vacuum-size=50M`"
            " and clear old files in data/out",
    "providers": "add or rotate a key in /etc/solus/solus.env, then "
                 "`sudo systemctl restart solus`",
    "audit_chain": "keep the log as evidence and report it; the store is not "
                   "rewritten from here",
}

# which signals mean "cannot serve at all" (said even in quiet hours)
SERVE = ("process", "store", "channel")
# AND THE POLLER IS SAID THE SAME WAY (12-20). The quiet window exists so a
# line he can read at breakfast does not arrive at 3am. This one is the
# opposite: it says the box cannot hear him, and the hours the window covers
# are the ones he is most likely to be awake and talking to it. Held, the line
# sat in selfmon_pending until 07:00 - the night he cannot reach Stick is the
# night it says nothing - and the two cases in
# tests/test_a_deaf_poller_is_said_to_him.py passed or failed by the hour the
# suite happened to run at, which is how they went red on CI at 06:00 UTC and
# green on the box at noon. The baseline pass already spoke the poller this
# way; the change pass was the one that still held it.
SPEAK_NOW = SERVE + ("poller",)


def _mb(n) -> int:
    return int((n or 0) // (1024 * 1024))


def in_quiet(hour: int, start: int, end: int) -> bool:
    """Local hour in [start, end), wrapping midnight when start > end."""
    if start == end:
        return False
    return hour >= start or hour < end if start > end else start <= hour < end


def chain_state(db_path: str) -> tuple[str, str]:
    """('ok'|'fail'|'skip'|'unknown', detail) for the audit hash chain.

    Shared with doctor() so the watch and the doctor run one check. `skip`
    is a build that keeps no chain, which is a fact and not a fault;
    `unknown` is a check that could not run, which counts as bad.
    """
    try:
        if not os.path.exists(db_path):
            return "skip", "no database yet, so no audit chain"
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            cols = {str(r[1]) for r in con.execute("PRAGMA table_info(audit)")}
            if not {"hash", "prev_hash"} <= cols:
                return "skip", "this build keeps no hash chain over the audit log"
            rows = con.execute(
                "SELECT id, hash, prev_hash FROM audit ORDER BY id").fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        return "unknown", words(e)
    prev, broken = "", []
    for rid, h, ph in rows:
        if (ph or "") != prev:
            broken.append(int(rid))
        prev = h or ""
    if broken:
        return "fail", (f"the audit chain breaks at {len(broken)} row(s), "
                        f"first id {broken[0]}")
    return "ok", f"the audit chain verifies across {len(rows)} rows"


def _poll_age(store) -> float | None:
    try:
        raw = store.kv_get("tg_last_poll", "")
        return time.time() - float(raw) if raw else None
    except (TypeError, ValueError):
        return None


class Watcher:
    """One instance per process: `await app.watch.tick()` on a timer."""

    def __init__(self, store, cfg, send, *, now=time.time, confirm=CONFIRM,
                 probe_app=None):
        self.store = store
        self.cfg = cfg
        self.send = send
        self._now = now
        self.confirm = max(1, int(confirm))
        self._probe_app = probe_app   # tests inject this instead of a socket

    # ---------------------------------------------------------- the checks
    def _quiet_now(self, now: float | None = None) -> bool:
        """Is this his quiet window right now?

        The hour comes from his zone, never the box's: the box runs UTC and a
        23:00-07:00 window read there is 05:30-13:30 for him (main 12-16)."""
        from . import quiet as _q
        cfg = self.cfg
        return in_quiet(_q.hour_in(getattr(cfg, "timezone", "") or "",
                                   self._now() if now is None else now),
                        getattr(cfg, "quiet_start", 23),
                        getattr(cfg, "quiet_end", 7))

    def _app_port_ok(self) -> bool:
        if self._probe_app is not None:
            return bool(self._probe_app())
        try:
            socket.create_connection(("127.0.0.1", int(self.cfg.app_port)),
                                     1.0).close()
            return True
        except OSError:
            return False

    def _safe(self, out: dict, name: str, level: str, fn) -> None:
        """Run one check. A check that cannot run is not healthy: it becomes
        a bad signal that says why, never a silent pass."""
        try:
            sig = fn()
        except Exception as e:      # noqa: BLE001
            out[name] = {"ok": False, "level": level,
                         "detail": f"the {name} check could not run "
                                   "(" + words(e) + ")"}
            return
        sig.setdefault("level", level)
        out[name] = sig

    def signals(self) -> dict:
        """{name: {ok, detail, level}}. `ok` False covers a check that could
        not run, because a check that cannot run is not healthy."""
        from . import health
        out = {}
        data = self.cfg.data_dir

        def _process():
            lock = health.lock_state(data)
            return {"ok": lock == "held",
                    "detail": f"the data-dir lock is {lock}"}

        def _store_sig():
            st = health._store(data)
            return {"ok": bool(st["ok"]),
                    "detail": "the store opens" if st["ok"]
                    else f"the store will not open ({st['error']})"}

        def _channel_sig():
            if getattr(self.cfg, "app_api", False):
                ok = self._app_port_ok()
                return {"ok": ok,
                        "detail": "the app api is listening" if ok else
                        f"the app api is not listening on {self.cfg.app_port}"}
            if getattr(self.cfg, "telegram_enabled", False):
                age = _poll_age(self.store)
                if age is None:
                    return {"ok": False,
                            "detail": "the bot has never polled"}
                ok = age <= POLL_STALE_S
                return {"ok": ok,
                        "detail": "the bot is polling" if ok else
                        f"the bot has not polled for {int(age / 60)}m"}
            return {"ok": False, "detail": "no channel is enabled"}

        def _poller_sig():
            # THE CHANNEL THAT ACTUALLY CARRIES HIS MESSAGES (12-18). The
            # channel signal above answers about the app api when it is on,
            # which on his box it is - so a deaf Telegram poller was invisible
            # to this watcher entirely, and health's ok false had no reader.
            if not getattr(self.cfg, "telegram_enabled", False):
                return {"ok": True, "suppressed": True,
                        "detail": "telegram is off"}
            stopped = str(self.store.kv_get("poll_stopped", "") or "")
            age = _poll_age(self.store)
            if stopped:
                return {"ok": False,
                        "detail": "the poller gave up: " + stopped[:120]}
            if age is None:
                return {"ok": False, "detail": "the bot has never polled"}
            return {"ok": age <= POLL_DEAF_S,
                    "detail": ("the poll round trip is %.0fs old" % age)}

        def _disk_sig():
            # the threshold is his (disk_warn_percent), the breakdown and the
            # advice come from diskguard, and a check that cannot measure is
            # not healthy
            from . import diskguard
            m = diskguard.measure(data)
            if not m["ok"]:
                return {"ok": False,
                        "detail": diskguard.line(m).removeprefix("disk: ")}
            from . import diskfull
            if diskfull.active(self.store):
                # writes are failing right now: that outranks the percentage
                return {"ok": False,
                        "detail": diskfull.line(self.store).removeprefix(
                            "disk: ")}
            pct = int(getattr(self.cfg, "disk_warn_percent", 85))
            return {"ok": not diskguard.over(m, pct),
                    "detail": diskguard.line(m, pct).removeprefix("disk: ")}

        def _chain_sig():
            state, detail = chain_state(os.path.join(data, "solus.db"))
            return {"ok": state not in ("fail", "unknown"), "detail": detail}

        self._safe(out, "process", "serve", _process)
        self._safe(out, "store", "serve", _store_sig)
        self._safe(out, "channel", "serve", _channel_sig)
        # THE POLLER IS ITS OWN SIGNAL (12-18): the channel above answers about
        # the app api when it is on, and a deaf Telegram poller is a different
        # fault with a different reader.
        self._safe(out, "poller", "serve", _poller_sig)
        self._safe(out, "disk", "degraded", _disk_sig)
        def _memory_sig():
            # the box's own limit, not a guess: a paused box says so once,
            # with what it has held back
            from . import mempressure
            m = mempressure.measure()
            if not m["ok"]:
                return {"ok": False,
                        "detail": "memory cannot be measured, so this is not "
                                  "a healthy reading"}
            st = mempressure.decide(
                m, int(getattr(self.cfg, "mem_pause_percent", 85)),
                int(getattr(self.cfg, "mem_resume_percent", 70)),
                getattr(self, "_mem_state", mempressure.OK))
            self._mem_state = st
            held = list(getattr(self, "_held", []))
            return {"ok": st != mempressure.PAUSED,
                    "detail": mempressure.line(
                        st, m, held,
                        int(getattr(self.cfg, "mem_pause_percent", 85)),
                        int(getattr(self.cfg, "mem_resume_percent", 70))
                    ).removeprefix("memory: ")}

        def _clock_sig():
            from . import clockskew
            line = clockskew.line(self.store)
            if not line:
                return {"ok": True, "detail": "the clock agrees"}
            return {"ok": False, "detail": line.removeprefix("clock: ")}

        self._safe(out, "providers", "degraded", self._providers)
        self._safe(out, "clock", "degraded", _clock_sig)
        self._safe(out, "memory", "degraded", _memory_sig)
        if out.get("store", {}).get("ok") is False:
            # the chain lives in that database: saying "the chain breaks" on
            # top of "the store will not open" is the same failure twice
            out["audit_chain"] = {"ok": True, "level": "degraded",
                                  "detail": "not checked: the store will not "
                                            "open", "suppressed": True}
        else:
            self._safe(out, "audit_chain", "degraded", _chain_sig)
        return out

    def _providers(self) -> dict:
        """Every enabled provider unusable for a stretch is the failure that
        otherwise shows up as a turn that says nothing."""
        try:
            states = self._states()
        except Exception as e:      # noqa: BLE001
            return {"ok": False, "level": "degraded",
                    "detail": "provider state will not read "
                              "(" + words(e) + ")"}
        if states is None:
            return {"ok": True, "level": "degraded",
                    "detail": "no provider states to read"}
        usable = [s for s in states
                  if s.get("state") not in ("disabled", "catalog")]
        ready = [s for s in usable if s.get("state") == "ready"]
        now = self._now()
        if ready or not usable:
            self.store.kv_set(KV_DOWN_SINCE, "")
            return {"ok": True, "level": "degraded",
                    "detail": f"{len(ready)}/{len(usable)} providers ready"}
        try:
            since = float(self.store.kv_get(KV_DOWN_SINCE, "0") or 0)
        except ValueError:
            since = 0.0
        if not since:
            self.store.kv_set(KV_DOWN_SINCE, str(now))
            since = now
        mins = int((now - since) / 60)
        ok = mins < PROVIDERS_DOWN_MIN
        return {"ok": ok, "level": "degraded",
                "detail": f"all {len(usable)} providers are unusable "
                          f"({mins}m)" if not ok else
                          f"all {len(usable)} providers are unusable "
                          f"({mins}m, not yet {PROVIDERS_DOWN_MIN}m)"}

    def _states(self):
        llm = getattr(self, "llm", None)
        if llm is None:
            llm = getattr(self.cfg, "_llm", None)
        return llm.provider_states() if llm is not None else None

    # ------------------------------------------------------- the state machine
    def _load(self, key: str, default):
        try:
            raw = self.store.kv_get(key, "")
            return json.loads(raw) if raw else default
        except (ValueError, TypeError):
            return default

    def _line(self, name: str, sig: dict, *, recovered: bool) -> str:
        if name == "poller":
            # what he is told, and nothing else: the detail is for /status
            return POLLER_BACK if recovered else POLLER_WORDS
        if recovered:
            return f"stick: {sig['detail']}. Nothing to do."
        fix = FIX.get(name, "")
        detail = sig["detail"]
        line = f"stick: {detail}"
        return f"{line} - {fix}." if fix else line + "."

    async def _say(self, lines: list[str]) -> None:
        """One message. The first line leads; anything else that changed in
        the same pass follows as a short clause, so a cascade is one line."""
        head = lines[0]
        rest = [ln.split(" - ")[0].removeprefix("stick: ").rstrip(".")
                for ln in lines[1:]]
        if rest:
            head = head.rstrip(".") + "; also " + "; ".join(rest) + "."
        await self.send(head)

    async def tick(self, only: tuple[str, ...] | None = None) -> str:
        """One pass. Returns what it did: baseline | unchanged | watching |
        sent | held | sent_pending | error.

        `only` narrows the pass to those signals, so the fast poller loop can
        ask its one question without also opening the store, the disk and the
        provider list every minute.
        """
        try:
            sigs = self.signals()
        except Exception as e:      # noqa: BLE001
            return "error"
        if only:
            sigs = {k: v for k, v in sigs.items() if k in only}
        state = self._load(KV_STATE, {})
        confirm = self._load(KV_CONFIRM, {})
        if not state:
            # a fresh start records where things stand and says nothing: it
            # has nothing to compare against, and a box that comes up broken
            # is the first pass's business, not a change
            state = {n: ("ok" if s["ok"] else "bad")
                     for n, s in sigs.items() if not s.get("suppressed")}
            self.store.kv_set(KV_STATE, json.dumps(state))
            # A FAULT THAT PREDATES THE FIRST PASS IS STILL A FAULT (12-18):
            # a box that boots deaf recorded "bad" here and said nothing until
            # it changed, so the one case that matters most was silent. The
            # signals that mean "cannot serve" speak now.
            early = [self._line(n, sigs[n], recovered=False)
                     for n, s in state.items()
                     if s == "bad" and n in SPEAK_NOW]
            if early:
                await self._say(early[:1])
            return "baseline"
        pending = self._load(KV_PENDING, [])
        sent = self._load(KV_SENT, {})
        # WHAT WAS TRUE BEFORE THIS PASS (12-18): a line that cannot be sent has
        # not been said, so the state it changed has to go back. Without these
        # copies the state was persisted before the send, and a failed send left
        # the fault recorded as told for REPEAT_AFTER_S - six hours of silence
        # about a box he cannot reach.
        state_before = json.loads(json.dumps(state))
        sent_before = json.loads(json.dumps(sent))
        confirm_before = json.loads(json.dumps(confirm))
        pending_before = list(pending)
        now = self._now()
        cfg = self.cfg
        quiet = self._quiet_now(now)

        to_send: list[tuple[str, str]] = []
        recovered: set[str] = set()
        changed = False
        for name, sig in sigs.items():
            if sig.get("suppressed"):
                continue
            want = "ok" if sig["ok"] else "bad"
            have = state.get(name)
            if have == want:
                confirm.pop(name, None)
                continue
            cand = confirm.get(name)
            if not cand or cand[0] != want:
                confirm[name] = [want, 1]
                changed = True
                continue
            cand[1] += 1
            changed = True
            if cand[1] < self.confirm:
                continue
            # confirmed: this is a real state change
            state[name] = want
            confirm.pop(name, None)
            if want == "bad":
                line = self._line(name, sig, recovered=False)
                if name not in SPEAK_NOW and quiet:
                    if line not in pending:
                        pending.append(line)
                    continue
                to_send.append((name, line))
            elif have == "bad":
                to_send.append((name, self._line(name, sig, recovered=True)))
                # A RECOVERY ENDS THE EPISODE, SO THE NEXT ONE IS NEW (12-18):
                # REPEAT_AFTER_S exists so one bad episode is not re-said every
                # tick. It must not also silence the next episode - he was told
                # "messages are reaching me again" and then went deaf in
                # silence. Clearing the stamp on recovery keeps the dedupe
                # inside an episode and drops it between episodes.
                sent.pop("line:" + name, None)
                recovered.add(name)
            sent[name] = now

        # quiet hours end: the held lines go out, once, oldest first
        if pending and not quiet:
            to_send.extend(("held", ln) for ln in pending)
            pending = []

        # the same signal is not re-said inside REPEAT_AFTER_S: a flap that
        # is real but repetitive gets one line, not a stream
        # a recovery is always worth one line; a repeat of the same bad
        # signal inside REPEAT_AFTER_S is not
        deduped: list[str] = []
        for name, line in sorted(to_send,
                                 key=lambda x: x[0] not in SERVE):
            # a recovery is not deduped and does not start a window: it ends
            # one (see `recovered` above)
            if "Nothing to do" not in line and name not in recovered:
                stamp = sent.get("line:" + name, 0)
                if now - float(stamp or 0) < REPEAT_AFTER_S:
                    continue
                sent["line:" + name] = now
            deduped.append(line)

        self.store.kv_set(KV_STATE, json.dumps(state))
        self.store.kv_set(KV_CONFIRM, json.dumps(confirm))
        self.store.kv_set(KV_PENDING, json.dumps(pending))
        self.store.kv_set(KV_SENT, json.dumps(sent))

        if deduped:
            # one message per tick, however many signals moved: the worst
            # one leads and the rest are folded in as a clause
            try:
                await self._say(deduped)
            except Exception:
                # THE LINE DID NOT REACH HIM, SO IT HAS NOT BEEN SAID (12-18):
                # this is the case the poller signal exists for - the channel
                # that is broken is the one the notice travels over - so the
                # pass is put back as it was and the next one tries again,
                # instead of waiting out REPEAT_AFTER_S on a message that never
                # arrived.
                self.store.kv_set(KV_STATE, json.dumps(state_before))
                self.store.kv_set(KV_SENT, json.dumps(sent_before))
                self.store.kv_set(KV_CONFIRM, json.dumps(confirm_before))
                self.store.kv_set(KV_PENDING, json.dumps(pending_before))
                raise
            return "sent"
        if pending and quiet:
            return "held"
        return "watching" if changed else "unchanged"


def register(app) -> Watcher:
    """One-line hook: app.watch = Watcher(...). The agent's loop calls
    `await app.watch.tick()` every cfg.selfmon_minutes."""
    cfg = app.cfg

    async def send(text):
        # THE FUNNEL, LIKE EVERY OTHER LINE HE GETS (main 12-16): this called
        # app.tg.send directly, so a watch that fired skipped every guard and
        # left no delivery row behind it.
        await app._say(text, proactive=True)
        api = getattr(app, "appapi", None)
        if api is not None:
            api.emit("proactive", text=text)

    w = Watcher(app.store, cfg, send)
    w.llm = getattr(app, "llm", None)
    app.watch = w
    return w
