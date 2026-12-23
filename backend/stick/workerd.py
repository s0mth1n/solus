"""Worker subprocess entry (limits.worker_process_mode): one job, one
process. The parent spawns this with cwd = the task scratch, a scrubbed
env plus the provider keys the model loop needs (never the Telegram
token, so a hijacked job can never message as the bot), its own session
and rlimits, and kills the process group on timeout.

Telegram side effects go to stdout as JSON lines; the parent relays them
through its own tg, so the report and delivery path stays the existing
one. Store access is the shared sqlite (WAL + busy timeout), so task
status, the access manifest and grant-resume work unchanged.
"""
import asyncio
import json
import os
import signal
import sys
import threading
import time


def memory_ceiling_line(cap_mb: int, resident_mb: int) -> str:
    """The line this worker writes when it is over its ceiling, or "".

    RLIMIT_AS cannot be the ceiling on every platform (issue #300: on bionic
    the cap stops the interpreter before it runs a line), so the ceiling that
    is left measures what the process actually holds. Resident memory is that
    number; address space is not.
    """
    if cap_mb > 0 and resident_mb > cap_mb:
        return (f"worker over its memory ceiling: resident {resident_mb} MB "
                f"over the {cap_mb} MB ceiling - stopping this job")
    return ""


def rss_mb() -> int:
    """This process's resident memory in MB, 0 when it cannot be read."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    return 0


def die_over_memory(line: str) -> None:
    """Say it, then die the way the kernel's own out-of-memory kill does.

    The line goes to stderr first and is flushed: the parent holds this
    child's stderr as a FILE, not a pipe, so what is written before the
    signal is on disk even though the kill lands mid-flight. A worker that
    dies saying nothing is the defect #300 is about.
    """
    try:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
    except Exception:      # noqa: BLE001 - the death stands either way
        pass
    os.kill(os.getpid(), signal.SIGKILL)


def limits_event() -> dict:
    """What this worker actually got, as the kernel tells it.

    The parent logs this before anything else the child says. #300: a
    configured ceiling that never reached the child looks exactly like one
    that did and was too small, and on the phone that ambiguity cost an
    evening - the lane raised worker_mem_mb to 16384 and the worker still did
    not start, with nothing on the box able to say whether the number had
    arrived.
    """
    import resource
    ev = {"kind": "limits", "pid": os.getpid()}
    for name, hard_name, which, div in (
            ("as_mb", "as_hard_mb", resource.RLIMIT_AS, 1024 * 1024),
            ("cpu_s", "cpu_hard_s", resource.RLIMIT_CPU, 1),
            ("fsize_mb", "fsize_hard_mb", resource.RLIMIT_FSIZE,
             1024 * 1024)):
        try:
            soft, hard = resource.getrlimit(which)
        except (OSError, ValueError):
            continue
        ev[name] = (-1 if soft == resource.RLIM_INFINITY
                    else int(soft // div))
        ev[hard_name] = (-1 if hard == resource.RLIM_INFINITY
                         else int(hard // div))
    ev["rss_mb"] = rss_mb()
    return ev


def start_memory_watch(cap_mb: int, interval: float = 0.5,
                       rss=None, die=None):
    """Watch this worker's resident memory against cap_mb; 0 = no watch.

    A thread, not a timer on the loop: the job this catches is the one that
    is holding the loop. Daemon, so it can never be the reason a worker stays
    alive. Returns the thread, so a test can join it.
    """
    if cap_mb <= 0:
        return None
    rss = rss or rss_mb
    die = die or die_over_memory

    def loop() -> None:
        while True:
            time.sleep(interval)
            line = memory_ceiling_line(cap_mb, rss())
            if line:
                die(line)
                return

    t = threading.Thread(target=loop, name="solus-worker-memory",
                         daemon=True)
    t.start()
    return t


class LineTG:
    """The tg surface the worker loop uses, proxied to stdout."""

    chat_id = 1

    def _emit(self, kind: str, **kw) -> None:
        try:
            print(json.dumps({"kind": kind, **kw})[:4000], flush=True)
        except Exception:
            pass

    async def send(self, text, reply_to=None, buttons=None):
        self._emit("send", text=str(text), reply_to=reply_to)
        return 0

    async def send_document(self, path, caption="", name=None):
        self._emit("doc", path=str(path), caption=str(caption or ""),
                   name=str(name or ""))

    async def send_photo(self, path, caption="", reply_to=None):
        self._emit("photo", path=str(path), caption=str(caption or ""))

    async def react(self, message_id, emoji="\U0001f440"):
        # the emit is all a worker can know: the parent does the send, and
        # the child cannot see whether it landed (12-17)
        self._emit("react", message_id=message_id, emoji=str(emoji))
        return None

    async def answer_callback(self, callback_id, text=""):
        self._emit("cb", text=str(text or ""))

    async def edit_message(self, message_id, text, verbatim=False):
        # verbatim rides the event: an edit that quotes a command must not be
        # rewritten by the prose rules on the far side of this pipe
        self._emit("edit", message_id=message_id, text=str(text),
                   verbatim=bool(verbatim))
        # and this is all a worker can know: the parent does the edit, and the
        # child cannot see whether it landed (12-17). False is the honest
        # answer, so a caller here never treats a silence as a delivery.
        return False

    async def typing(self):
        pass

    def typing_start(self):
        pass

    async def typing_stop(self):
        pass

    async def file_bytes(self, fid):
        return b""


def _forward_result(app) -> None:
    """The worker loop queues its final result for the delivery loop;
    that loop lives in the parent, so hand the entry over via stdout."""
    try:
        res = app.results.get_nowait()
    except Exception:
        # the child's loop never put a result: say so, or the parent's log
        # shows a finished task and no result line with no explanation
        print(json.dumps({"event": "results_forward_empty"}), flush=True)
        return
    try:
        print(json.dumps({"kind": "result", "res": res}), flush=True)
        print(json.dumps({"event": "results_forward",
                          "id": (res or {}).get("task_id"),
                          "files": len((res or {}).get("files") or []),
                          "text_len": len(str((res or {}).get("text") or ""))}),
              flush=True)
    except Exception:
        pass


def main() -> None:
    # THE CEILING THAT WORKS EVERYWHERE, FIRST (issue #300): started before
    # the heavy imports, so a worker that is already too big is caught while
    # it can still say so. 0 = no ceiling configured.
    try:
        _cap = int(os.environ.get("SOLUS_WORKER_MEM_MB") or 0)
    except ValueError:
        _cap = 0
    start_memory_watch(_cap)
    print(json.dumps(limits_event()), flush=True)
    # the worker is a process of its own, so it owns its umask: set first,
    # before anything is written (12-19, row 140 - the app object no longer
    # sets it for whoever constructs one)
    from . import privatefs
    privatefs.harden()
    task_id = int(sys.argv[1])
    cfg_path = os.environ["SOLUS_WORKER_CONFIG"]
    from . import config as cfgmod
    from .agent import Stick
    from .llm import LLM
    from .store import Store
    cfg = cfgmod.load(cfg_path)
    # THE CHILD ARMS ITS OWN (main 12-21, #538): the environment it is given
    # is scrub_env()'s and inherits nothing the app set, so passing this down
    # would be the #535 shape again. Armed before the store opens, because
    # the crash this is for is inside a SQLite commit (#282).
    from . import crashdump as _crashdump
    _crashdump.arm(cfg.data_dir, f"worker:{task_id}")
    store = Store(cfg.data_dir)
    row = store.task_get(task_id)
    if row is None:
        print(json.dumps({"kind": "exit", "status": "missing"}), flush=True)
        return
    app = Stick(cfg, store, LLM(cfg), LineTG(), worker_child=True)
    kw = {}
    ms = os.environ.get("SOLUS_WORKER_MAX_STEPS")
    if ms:
        kw["max_steps"] = int(ms)
    try:
        asyncio.run(app._worker_run(task_id, row["title"], row["brief"],
                                    **kw))
    except Exception as e:
        # the parent still finalizes from the task row: say what broke
        print(json.dumps({"kind": "crash",
                          "error": f"{type(e).__name__}: {e}"[:500]}),
              flush=True)
    _forward_result(app)
    status = None
    try:
        row = store.task_get(task_id)
        status = row["status"] if row else "missing"
    except Exception:
        pass
    print(json.dumps({"kind": "exit", "status": status}), flush=True)


if __name__ == "__main__":
    main()
