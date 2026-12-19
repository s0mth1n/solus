"""Embedded entry point for hosting the agent inside the Android app.

start(config_path) runs the agent loop on its own thread with its own
asyncio loop and returns at once; stop() shuts it down and joins. The
config is a JSON file written by the app (see config.load). No TTY, no
signals and no shell are required."""

from __future__ import annotations

import asyncio
import os
import threading
import time

_state: dict = {"thread": None, "loop": None, "stop": None, "error": "",
                "config": ""}
_lock = threading.Lock()


def status() -> dict:
    t = _state["thread"]
    return {"running": bool(t and t.is_alive()), "error": _state["error"]}


async def _run(cfg_path: str, ready: threading.Event) -> None:
    from . import config as config_mod
    from .agent import Solus
    from .llm import LLM
    from .store import Store
    from .pairing import Pairing
    from .telegram import Telegram
    from .__main__ import acquire_lock

    cfg = config_mod.load(cfg_path)
    if cfg.telegram_on and not cfg.telegram_token:
        raise RuntimeError("telegram is on but the bot token is missing")
    if not cfg.telegram_enabled and not cfg.app_api:
        raise RuntimeError("no front door: set a Telegram token and "
                           "allowed_users, or turn on services.app_api")
    if not cfg.any_usable():
        raise RuntimeError("no provider has an API key yet")
    # THE CLAIM IS A TOKEN, NOT AN FD (B12, 12-19): acquire_lock returns the
    # dirlock token since the claim moved to the Store, and this still called
    # os.close() on it. Every clean stop on the phone ended in a TypeError as
    # the run's error, and the claim was never released, so the data dir read
    # "held" with no agent in it. release() is the matching call.
    from . import dirlock
    lock = acquire_lock(cfg.data_dir)
    store = Store(cfg.data_dir)
    llm = LLM(cfg)
    if cfg.telegram_enabled:
        tg = Telegram(cfg.telegram_token, cfg.allowed_users, store,
                      pairing=Pairing(os.path.join(cfg.data_dir, "telegram_pairing.json")))
    else:
        from .telegram import NullTG
        tg = NullTG()
    app = Solus(cfg, store, llm, tg)
    stop = asyncio.Event()
    _state["stop"] = stop
    try:
        await tg.setup()
        ready.set()
        runner = asyncio.create_task(app.run_forever())
        waiter = asyncio.create_task(stop.wait())
        await asyncio.wait({runner, waiter},
                           return_when=asyncio.FIRST_COMPLETED)
        if not runner.done():
            await app.shutdown()
            await tg.close()
            await asyncio.wait({runner}, timeout=5)
        if not runner.done():
            runner.cancel()
            await asyncio.wait({runner}, timeout=2)
        waiter.cancel()
        if runner.done() and not runner.cancelled() and runner.exception():
            raise runner.exception()
    finally:
        await llm.close()
        await tg.close()
        store.close()
        dirlock.release(lock)


def start(config_path: str, wait: float = 20.0) -> dict:
    """Start the agent in a background thread. Returns status().

    A SECOND START WITH A DIFFERENT CONFIG SAYS SO (12-19). start() returned
    the live run's status whenever anything was running, so a caller that
    asked for config B was handed A's status and told "running" - a start()
    that did not start, with no way to tell from the answer. The same config
    is still idempotent (that is the app calling start twice on its own
    config); a different one is an error the caller can see, because
    stopping the live run and starting another from inside a start() is a
    restart this function does not own.
    """
    with _lock:
        if status()["running"]:
            live = _state.get("config") or ""
            asked = os.path.abspath(str(config_path))
            if live and asked and os.path.abspath(live) != asked:
                st = status()
                st["error"] = (
                    f"the agent is already running {live}; stop it before "
                    f"starting {asked}")
                return st
            return status()
        _state["error"] = ""
        # THE STOP BELONGS TO THIS RUN (main 12-17): _state["stop"] is only
        # replaced once the new run has booted far enough to make its own, so
        # a stop that landed before that signalled the previous run's event -
        # already fired - and returned with the new agent still starting. Two
        # agents, one stop. Clearing it here makes stop() wait for this run.
        _state["stop"] = None
        ready = threading.Event()

        def target():
            loop = asyncio.new_event_loop()
            _state["loop"] = loop
            try:
                loop.run_until_complete(_run(config_path, ready))
            except BaseException as e:  # report to the app, never crash it
                _state["error"] = f"{type(e).__name__}: {e}"[:300]
                ready.set()
            finally:
                loop.close()
                _state["loop"] = None

        _state["config"] = os.path.abspath(str(config_path))
        t = threading.Thread(target=target, name="solus-agent", daemon=True)
        _state["thread"] = t
        t.start()
    ready.wait(wait)
    if _state["error"]:
        t.join(5)               # a failed start has finished by now
    return status()


def stop(timeout: float = 15.0) -> dict:
    """Ask the loop to stop and wait for the thread.

    The event that is signalled is the live run's, not whichever one the last
    run left behind: start() clears it and this waits for the run to make its
    own, because a stop that arrives in that window used to signal a fired
    event and leave the new agent running (main 12-17). The wait is bounded,
    so a run that never gets that far is still joined or reported."""
    t = _state["thread"]
    deadline = time.monotonic() + min(2.0, max(0.0, timeout))
    while (t and t.is_alive()
           and (_state["loop"] is None or _state["stop"] is None)
           and time.monotonic() < deadline):
        time.sleep(0.01)
    loop, ev = _state["loop"], _state["stop"]
    if loop and ev and t and t.is_alive():
        loop.call_soon_threadsafe(ev.set)
        t.join(timeout)
    return status()
