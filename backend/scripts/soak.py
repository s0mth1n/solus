#!/usr/bin/env python3
"""Run a soak: boot Solus on the fakes and drive N turns.

    python3 backend/scripts/soak.py --turns 2000 --every 200

It boots the app the way the tests do (fake Telegram, mock model), drives the
mixed turns in stick/soak.py, and prints what grew. Nothing here talks to the
network or to a real chat: it is the same harness the suite uses.

The exit code is 0 whatever the numbers are. A soak is a measurement; the
bounds live in the tests that read this engine (tests/test_a_soak_does_not_grow
_the_task_list.py), so a run that reports growth is evidence for a fix, not a
failure of this script.
"""
import argparse
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)
sys.path.insert(0, os.path.join(BACKEND, "tests"))

from stick import soak  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--turns", type=int, default=2000)
    ap.add_argument("--every", type=int, default=200)
    ap.add_argument("--settle", type=float, default=0.0,
                    help="seconds to let background work run after a turn")
    ap.add_argument("--keep", action="store_true",
                    help="keep the data dir and print where it is")
    args = ap.parse_args(argv)

    from test_core import make_app      # the suite's own harness

    tmp = tempfile.mkdtemp(prefix="solus-soak-")
    script = {"front": [soak.front_step], "worker": [soak.worker_step]}

    async def go():
        app, srv = make_app(tmp, script)
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            return await soak.drive(app, turns=args.turns, every=args.every,
                                    settle=args.settle, server=srv)
        finally:
            delivery.cancel()
            srv.stop()

    result = asyncio.run(go())
    print(soak.report(result))
    if args.keep:
        print("\ndata dir: %s" % tmp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
