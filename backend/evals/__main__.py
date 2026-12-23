"""Gate regression suite: python3 -m evals [--only NAME] [--json FILE]
[--timeout SECONDS] [--strict]. Pass/fail only. It is not a model eval and
produces no quality score."""
import argparse
import asyncio
import json
import os
import sys
import time
import traceback


def run_all(only: str = "", timeout: float = 90.0, scenarios=None) -> list:
    from .env import Env, Skip
    from .scenarios import SCENARIOS
    out = []
    for fn in (scenarios if scenarios is not None else SCENARIOS):
        if only and only not in fn.__name__:
            continue
        env = Env()
        t0 = time.time()
        status, detail = "PASS", ""
        try:
            asyncio.run(asyncio.wait_for(_one(fn, env), timeout))
        except Skip as e:
            status, detail = "SKIP", str(e)
        except ScenarioTimeout as e:
            status, detail = "FAIL", str(e)
        except asyncio.TimeoutError:
            status, detail = "FAIL", f"timed out after {timeout:g}s"
        except AssertionError as e:
            status, detail = "FAIL", str(e) or "assertion failed"
        except Exception as e:                   # a crash is a failure too
            status = "FAIL"
            tb = traceback.extract_tb(e.__traceback__)[-1]
            detail = f"{type(e).__name__}: {e} ({os.path.basename(tb.filename)}:{tb.lineno})"
        xf = getattr(fn, "xfail", "")
        if xf and status == "FAIL":
            status, detail = "XFAIL", f"known failing ({xf}): {detail}"
        elif xf and status == "PASS":
            status, detail = "FAIL", (f"unexpectedly passes: remove the "
                                      f"xfail mark for {xf}")
        out.append({"name": fn.__name__,
                    "what": (fn.__doc__ or "").strip().split("\n")[0],
                    "status": status, "detail": detail[:600],
                    "seconds": round(time.time() - t0, 2)})
    return out


class ScenarioTimeout(Exception):
    """A wait INSIDE the scenario fired.

    It is not the harness's own cap: the harness stops the whole scenario at
    `timeout`, and a scenario that gives up on one card after 5 seconds is a
    different event with a different cause. Reporting both as "timed out
    after 90s" makes a five-second wait look like an unmeasured scenario.
    """


async def _one(fn, env):
    try:
        await fn(env)
    except asyncio.TimeoutError as e:
        tb = traceback.extract_tb(e.__traceback__)[-1]
        raise ScenarioTimeout(
            "a wait inside the scenario timed out ("
            f"{os.path.basename(tb.filename)}:{tb.lineno})") from None
    finally:
        await env.close()


def report(results: list) -> str:
    lines = []
    w = max([len(r["name"]) for r in results] + [8])
    for r in results:
        lines.append(f"{r['status']:<5} {r['name']:<{w}} {r['seconds']:>6.2f}s"
                     + (f"  {r['detail']}" if r["detail"] else ""))
    n = {k: sum(1 for r in results if r["status"] == k)
         for k in ("PASS", "FAIL", "SKIP", "XFAIL")}
    lines.append(f"\n{n['PASS']} passed, {n['FAIL']} failed, "
                 f"{n['SKIP']} skipped, {n['XFAIL']} xfail, "
                 f"{len(results)} total")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m evals")
    ap.add_argument("--only", default="")
    ap.add_argument("--json", default="")
    ap.add_argument("--timeout", type=float, default=90.0)
    ap.add_argument("--strict", action="store_true",
                    help="a SKIP counts as a failure (use in CI)")
    a = ap.parse_args(argv)
    res = run_all(a.only, a.timeout)
    if not res:
        print("no scenario matched")
        return 2
    print("Stick gate regression suite (pass/fail, no quality score)")
    print(report(res))
    skips = [r["name"] for r in res if r["status"] == "SKIP"]
    if skips:
        print(f"{len(skips)} skipped: {', '.join(skips)}"
              + ("  (--strict: counted as failure)" if a.strict else ""))
    bad = any(r["status"] == "FAIL" for r in res) or (a.strict and skips)
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"results": res,
                       "ok": not bad, "skipped": len(skips)}, f,
                      indent=2)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
