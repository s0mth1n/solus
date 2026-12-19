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
import sys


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
    # the worker is a process of its own, so it owns its umask: set first,
    # before anything is written (12-19, row 140 - the app object no longer
    # sets it for whoever constructs one)
    from . import privatefs
    privatefs.harden()
    task_id = int(sys.argv[1])
    cfg_path = os.environ["SOLUS_WORKER_CONFIG"]
    from . import config as cfgmod
    from .agent import Solus
    from .llm import LLM
    from .store import Store
    cfg = cfgmod.load(cfg_path)
    store = Store(cfg.data_dir)
    row = store.task_get(task_id)
    if row is None:
        print(json.dumps({"kind": "exit", "status": "missing"}), flush=True)
        return
    app = Solus(cfg, store, LLM(cfg), LineTG(), worker_child=True)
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
