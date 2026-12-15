"""What does he actually receive when messages arrive seconds apart?

Every fixture in the suite builds the app with burst_debounce and chain_hold
set to zero, so the behaviour he meets every day - several short messages in a
row, seconds apart - has never been exercised. This runs the app with the
PRODUCTION defaults (read from the Config dataclass, not typed here), injects
messages at controlled intervals, and prints a timeline of what the owner
would receive: every outbound text and reaction with its time, in order.

It measures; it does not assert. The deliverable is knowing what he sees.

    python3 tools/timing_harness.py            # all cases
    python3 tools/timing_harness.py 1 3        # just those

Timings are real: the debounce and chain hold are the production seconds, so a
case takes 20-60s of wall clock. Nothing here runs in the gate.
"""
import asyncio
import dataclasses
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))
sys.path.insert(0, os.path.join(ROOT, "backend", "tests"))

from solus.agent import Solus          # noqa: E402
from solus.config import Config        # noqa: E402
from solus.llm import LLM              # noqa: E402
from solus.store import Store          # noqa: E402
from test_core import (FakeTG, MockLLMServer, Provider,  # noqa: E402
                       make_cfg)

# the production defaults, taken from the dataclass rather than retyped
PROD = {f.name: f.default for f in dataclasses.fields(Config)
        if f.name in ("burst_debounce", "chain_hold", "chain_max_hold",
                      "album_debounce")}
# measurement only: override a timing knob from the environment to ask "what
# would a narrower window cost", never to change the shipped default
for _k in ("burst_debounce", "chain_hold"):
    if os.environ.get("HARNESS_" + _k.upper()):
        PROD[_k] = float(os.environ["HARNESS_" + _k.upper()])

# silence this long after the last event ends the case. It has to exceed
# chain_hold (14s) plus a turn, or a harness that gives up early reports "no
# reply" about a reply that was still scheduled - which is exactly what the
# first version of this did to case 1.
QUIET = 22.0
CAP = 150.0           # never run a case longer than this


class TimedTG(FakeTG):
    """FakeTG that stamps everything the owner would see."""

    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.events = []

    def _at(self):
        return time.monotonic() - self.clock[0]

    async def send(self, text, reply_to=None, buttons=None):
        self.events.append((self._at(), "out", text))
        return await super().send(text, reply_to=reply_to, buttons=buttons)

    async def react(self, message_id, emoji="\U0001f440"):
        self.events.append((self._at(), "react", "to #%s" % message_id))
        return await super().react(message_id, emoji)


def build(script):
    srv = MockLLMServer(script)
    provs = [Provider(name="p1", base_url=srv.url, api_key_env="K1",
                      model="m1")]
    os.environ["K1"] = "test"
    cfg = make_cfg(tempfile.mkdtemp(prefix="timing-"), provs, **PROD)
    cfg.require_search = False
    clock = [time.monotonic()]
    tg = TimedTG(clock)
    app = Solus(cfg, Store(cfg.data_dir), LLM(cfg), tg)
    # the app's own trace goes to stdout as JSON; keep it, but out of the
    # timeline - only the events that explain a delay are printed
    traces = []
    app.trace = lambda event, **f: traces.append(
        (time.monotonic() - clock[0], event, f))
    app._traces = traces
    return app, srv, tg, clock


CASES = {
    1: dict(
        title="two messages three seconds apart",
        script={"front": [{"content": "It is 28C and clear in Pune."},
                          {"content": "Tomorrow: 30C, light cloud."}],
                "worker": [{"content": "done.\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "what's the weather in pune"),
               (3.0, "what about tomorrow")],
    ),
    2: dict(
        title="a short follow-up that changes the ask",
        script={"front": [{"content": "Draft: Ravi, I'll be late tonight."},
                          {"content": "Draft: Ravi, I'll be there by 7."}],
                "worker": [{"content": "done.\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "draft a message to ravi saying i'll be late"),
               (3.0, "no, say i'll be there by 7")],
    ),
    3: dict(
        title="a message arriving while a task is already running",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops under 60k: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "actually make it 80k")],
        quiet=20.0,
    ),
    4: dict(
        title="a burst of four",
        script={"front": [{"content": "Goa plan: fly Friday, back Sunday."}],
                "worker": [{"content": "done.\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "i need to plan the goa trip"),
               (1.0, "flying out friday"),
               (2.0, "back sunday"),
               (3.0, "under 20k")],
    ),
    5: dict(
        title="an amendment with no correction cue, judge says YES",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops under 60k: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "make the budget 80k")],
        judge=True, quiet=20.0,
    ),
    6: dict(
        title="the same amendment, judge says NO",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops under 60k: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "make the budget 80k")],
        judge=False, quiet=20.0,
    ),
    7: dict(
        title="a chain with real gaps (0, 5, 10, 15s)",
        script={"front": [{"content": "Goa plan: fly Friday, back Sunday."}],
                "worker": [{"content": "done.\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "i need to plan the goa trip"),
               (5.0, "flying out friday"),
               (10.0, "back sunday"),
               (15.0, "under 20k")],
    ),
    8: dict(
        title="SWALLOW CHECK: 'instead, research the 3 best free hosted llm apis'",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "instead, research the 3 best free hosted llm apis")],
        judge=False, quiet=12.0,
    ),
    9: dict(
        title="SWALLOW CHECK: 'no, send an email to the landlord'",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "no, send an email to the landlord")],
        judge=False, quiet=12.0,
    ),
    10: dict(
        title="SWALLOW CHECK: 'wait, i need a pdf of my resume'",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "wait, i need a pdf of my resume")],
        judge=False, quiet=12.0,
    ),
    11: dict(
        title="MISSED CHECK: 'actually Kopia not Borg'",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "actually Kopia not Borg")],
        judge=False, quiet=12.0,
    ),
    12: dict(
        title="MISSED CHECK: 'no, Malaka Spice not the German Bakery'",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "no, Malaka Spice not the German Bakery")],
        judge=False, quiet=12.0,
    ),
    13: dict(
        title="MISSED CHECK: 'wait, friday not saturday'",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "wait, friday not saturday")],
        judge=False, quiet=12.0,
    ),
    14: dict(
        title="SWALLOW CHECK: 'actually, research the best llm apis and compare them'",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "actually, research the best llm apis and compare them")],
        judge=False, quiet=12.0,
    ),
    15: dict(
        title="SWALLOW CHECK: 'wait, send an email to the landlord about this'",
        script={"front": [{"content": "On it - looking now."}],
                "worker": [{"delay": 20,
                            "content": "Laptops: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "wait, send an email to the landlord about this")],
        judge=False, quiet=12.0,
    ),
    16: dict(
        title="FINISHED CHECK: an amendment after the task has completed",
        script={"front": [{"content": "On it - looking now."},
                          {"content": "Done - the list is in the reply."},
                          {"content": "Updated to 80k."}],
                "worker": [{"content": "Laptops under 60k: ...\nSTATUS: DONE"}],
                "memory": [], "supersede": []},
        sends=[(0.0, "research the best budget laptops under 60k"),
               (8.0, "actually make it 80k")],
        judge=True, quiet=26.0,
    ),
}


async def run_case(n, spec):
    app, srv, tg, clock = build(spec["script"])
    # the relatedness judge (`_is_steer`) asks a model whether an amendment
    # belongs to a running task. A scripted mock cannot answer that, so a
    # case may pin the verdict and drive the steer path both ways.
    if "judge" in spec:
        verdict = spec["judge"]
        asked = []

        async def _judge(text, task, _v=verdict):
            asked.append((text, task["title"] if "title" in task.keys() else ""))
            return _v
        app._is_steer = _judge
        app._judge_asked = asked
    t0 = clock[0]
    events = tg.events
    mid = [0]

    async def inject():
        for delay, text in spec["sends"]:
            await asyncio.sleep(delay)
            mid[0] += 1
            events.append((time.monotonic() - t0, "in", text))
            await app.handle({"text": text, "message_id": mid[0]})

    try:
        await inject()
        quiet = spec.get("quiet", QUIET)
        while time.monotonic() - t0 < CAP:
            await asyncio.sleep(0.5)
            last = max((e[0] for e in events), default=0.0)
            if time.monotonic() - t0 - last > quiet:
                break
    finally:
        srv.stop()

    print("\n=== CASE %d: %s ===" % (n, spec["title"]))
    print("timings: burst_debounce=%ss chain_hold=%ss chain_max_hold=%ss"
          % (PROD["burst_debounce"], PROD["chain_hold"],
             PROD["chain_max_hold"]))
    events.sort(key=lambda e: e[0])
    for t, kind, text in events:
        body = " ".join(str(text).split())[:150]
        print("  +%6.1fs  %-5s %s" % (t, kind.upper(), body))
    INTERESTING = {"chain_hold", "fast_delegate", "task_start", "task_finish",
                   "task_noted", "task_restarted", "steer_cue_no_judge",
                   "steer_skipped_question", "steer_skipped_creation_ask",
                   "handle_start", "turn_start", "turn_end", "results_put",
                   "burst_merge", "inbound"}
    for t, ev, f in getattr(app, "_traces", []):
        if "err" in ev or "fail" in ev or "exception" in ev:
            print("    ! +%6.1fs %s %s" % (t, ev, str(f)[:300]))
    print("  why:")
    for t, ev, f in getattr(app, "_traces", []):
        if ev in INTERESTING:
            detail = {k: v for k, v in f.items()
                      if k in ("n", "text", "mid", "title", "id", "status",
                               "path", "ok")}
            print("    +%6.1fs  %-12s %s" % (t, ev, detail))
    outs = [e for e in events if e[1] == "out"]
    ins = [e for e in events if e[1] == "in"]
    # what the run did to the task list: one task steered, or a second one
    try:
        rows = app.store.db.execute(
            "SELECT id, title, status FROM tasks ORDER BY id").fetchall()
        print("  tasks: %s" % [(r["id"], r["title"][:40], r["status"])
                               for r in rows])
        try:
            notes = app.store.db.execute(
                "SELECT task_id, text FROM task_notes").fetchall()
            print("  notes: %s" % [(n["task_id"], n["text"][:40])
                                   for n in notes])
        except Exception:
            pass
    except Exception:
        pass
    asked = getattr(app, "_judge_asked", None)
    if asked is not None:
        print("  judge: asked %d time(s) %s" % (len(asked), asked[:2]))
    end = time.monotonic() - t0
    if outs:
        print("  -> %d in, %d out; first reply at +%.1fs, last at +%.1fs, "
              "case closed at +%.1fs" % (len(ins), len(outs), outs[0][0],
                                         outs[-1][0], end))
    else:
        print("  -> %d in, NOTHING sent back; the app was quiet from +%.1fs "
              "and the case closed at +%.1fs" % (len(ins),
                                                 max((e[0] for e in ins),
                                                     default=0.0), end))


# ---- the sweep: every text from both rounds, on the judged path ----------
# The invariant: with the judge saying NO, each of these must get its own
# answered turn and leave NO note behind; with the judge saying AMEND, each
# must steer with a note. None may end as a note with no answer.
SWEEP = [
    # round 1 - fresh asks that a cue-based path swallowed
    "instead, research the 3 best free hosted llm apis",
    "no, send an email to the landlord",
    "wait, i need a pdf of my resume",
    # round 2 - corrections a pronoun list missed
    "actually Kopia not Borg",
    "no, Malaka Spice not the German Bakery",
    "wait, friday not saturday",
    # round 3 - fresh asks that a substitution shape swallowed
    "wait, research the best free llm apis, not the paid ones",
    "no, send an email to the landlord, not the agent",
    "actually, research llm pricing, not the free tier",
    # main's own example
    "no, i don't want the 60k one, not the 80k one",
    # and the correction the rule was first written for
    "actually make it 80k",
]


async def sweep(verdict, lo, hi):
    bad = 0
    for text in SWEEP[lo:hi]:
        app, srv, tg, clock = build({"front": [{"content": "On it - looking "
                                                "now."}],
                                     "worker": [{"delay": 30,
                                                 "content": "x\nSTATUS: DONE"}],
                                     "memory": [], "supersede": []})
        asked = []

        async def _judge(t, task, _v=verdict):
            asked.append(t)
            return _v
        app._is_steer = _judge
        t0 = clock[0]
        try:
            await app.handle({"text": "research the best budget laptops "
                                      "under 60k", "message_id": 1})
            await asyncio.sleep(1.0)
            await app.handle({"text": text, "message_id": 2})
            last = time.monotonic()
            while time.monotonic() - t0 < 40:
                await asyncio.sleep(0.5)
                now = time.monotonic()
                if now - last > 6 and (tg.events or now - t0 > 12):
                    if now - last > 6:
                        break
        finally:
            srv.stop()
        outs = [e for e in tg.events if e[1] == "out"]
        notes = []
        try:
            notes = [n["text"] for n in app.store.db.execute(
                "SELECT text FROM task_notes").fetchall()]
        except Exception:
            pass
        ok = (len(outs) >= 1 and not notes) if verdict is False \
            else (len(notes) == 1)
        if not ok:
            bad += 1
        print("%-56s judge=%-5s notes=%d outs=%d %s"
              % (text[:56], "AMEND" if verdict else "NEW", len(notes),
                 len(outs), "ok" if ok else "*** BAD"))
    return bad


async def main(argv):
    if "--sweep" in argv:
        v = argv[argv.index("--sweep") + 1].lower() in ("yes", "amend", "1")
        rng = [a for a in argv if "-" in a and a[0].isdigit()]
        lo, hi = (int(rng[0].split("-")[0]), int(rng[0].split("-")[1])) \
            if rng else (0, len(SWEEP))
        bad = await sweep(v, lo, hi)
        print("\nsweep judge=%s: %d bad of %d"
              % ("AMEND" if v else "NEW", bad, hi - lo))
        return
    want = [int(a) for a in argv if a.isdigit()] or sorted(CASES)
    for n in want:
        await run_case(n, CASES[n])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
