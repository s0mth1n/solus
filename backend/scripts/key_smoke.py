#!/usr/bin/env python3
"""Paced smoke test for the key gateway, against the real keys.

It runs the pool the way the app will: one request every 60/rpm seconds,
through `KeyGateway.forward`, so the numbers it prints are the pool's own
behaviour on live keys - requests per minute actually achieved, upstream
429s actually seen, how the work spread across the keys and the accounts,
and the wait the pool names when it has nothing free.

Keys come from the environment, named here, never printed. Nothing in this
script writes a key to stdout, a file or an exception message.

    NIM_KEY_1=... NIM_KEY_2=... python3 scripts/key_smoke.py \
        --keys-env NIM_KEY_1,NIM_KEY_2 --accounts acct-a,acct-b \
        --seconds 75 --rpm 40

Exit code 0 when every request was served, 1 when the pool refused any.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from solus.config import Config, Provider          # noqa: E402
from solus.gateway import Busy, Gateway, KeyGateway, UnknownModel  # noqa: E402

MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
BASE = "https://integrate.api.nvidia.com/v1"


def _config(args) -> Config:
    envs = [e.strip() for e in args.keys_env.split(",") if e.strip()]
    accts = [a.strip() for a in (args.accounts or "").split(",") if a.strip()]
    if accts and len(accts) != len(envs):
        raise SystemExit("--accounts must name one account per key")
    provs = []
    for i, env in enumerate(envs, 1):
        if not os.environ.get(env):
            raise SystemExit(f"{env} is empty: no key in the environment")
        provs.append(Provider(
            name=f"nim-k{i}", base_url=args.base_url, api_key_env=env,
            model=args.model, max_tokens=16, timeout=60,
            account=accts[i - 1] if accts else f"acct-{i}"))
    return Config(telegram_token_env="T", allowed_users=[1],
                  providers=provs, data_dir=args.data_dir,
                  gateway_account_rpm=args.account_rpm,
                  gateway_account_rpd=args.account_rpd)


async def run(args) -> dict:
    cfg = _config(args)
    gw = KeyGateway(cfg)
    out = {"model": args.model, "keys": len(cfg.providers),
           "accounts": len({p.account or p.name for p in cfg.providers})}
    loaded = gw.load_grouping()      # a measured grouping, if one is cached
    out["grouping_loaded"] = loaded
    probe = await gw.probe_models()
    out["probe"] = {k: (len(v) if v else None) for k, v in probe.items()}
    if not any(v for v in probe.values()):
        out["error"] = "no key answered the model probe"
        return out

    interval = 60.0 / float(args.rpm)
    served = refused = failed = 0
    waits: list = []
    lat: list = []
    t0 = time.time()
    for n in range(int(args.requests)):
        due = t0 + n * interval
        gap = due - time.time()
        if gap > 0:
            await asyncio.sleep(gap)
        began = time.time()
        try:
            status, _h, _b = await gw.forward({
                "model": args.model, "max_tokens": 8,
                "messages": [{"role": "user", "content": "ping"}]})
        except Busy as e:
            refused += 1
            waits.append(round(e.wait, 1))
            continue
        except UnknownModel as e:
            failed += 1
            out["error"] = str(e)
            continue
        except Exception as e:                     # noqa: BLE001
            failed += 1
            out.setdefault("errors", []).append(type(e).__name__)
            continue
        lat.append(time.time() - began)
        if status == 200:
            served += 1
        else:
            failed += 1
    wall = time.time() - t0
    snap = gw.snapshot()
    out.update({
        "seconds": round(wall, 1),
        "attempted": int(args.requests),
        "served": served,
        "refused_all_busy": refused,
        "failed": failed,
        "rpm_achieved": round(served / (wall / 60.0), 1),
        "rpm_target": args.rpm,
        "upstream_429s": gw.stats.get("rate_limited", 0),
        "rotations": gw.stats.get("rotations", 0),
        "per_key": {k: v for k, v in gw.stats["by_key"].items()},
        "accounts_seen": {a: {"ceiling_rpm": d["ceiling_rpm"],
                              "learned_rpm": d["learned_rpm"],
                              "rpm_used": d["rpm_used"],
                              "served": d["served"],
                              "rate_limited": d["rate_limited"]}
                          for a, d in snap["accounts"].items()},
        "grouping": snap["grouping"],
        "waits_named_s": waits[:10],
        "latency_s": {"p50": round(_pct(lat, 50), 2) if lat else None,
                      "max": round(max(lat), 2) if lat else None},
    })

    # the surface itself, end to end, one call each way
    srv = Gateway(gw, host="127.0.0.1", port=0)
    await srv.start()
    try:
        import httpx
        async with httpx.AsyncClient(timeout=120) as c:
            url = f"http://127.0.0.1:{srv.port}/v1/chat/completions"
            payload = {"model": args.model, "max_tokens": 8,
                       "messages": [{"role": "user", "content": "ping"}]}
            r = await c.post(url, json=payload)
            out["http_status"] = r.status_code
            rs = await c.post(url, json=dict(payload, stream=True))
            out["http_stream_status"] = rs.status_code
            out["http_stream_bytes"] = len(rs.content)
    finally:
        await srv.stop()
    return out


def _pct(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    k = min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1))))
    return s[k]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--keys-env", default="NIM_KEY_1,NIM_KEY_2,NIM_KEY_3,NIM_KEY_4",
                    help="comma list of env var NAMES holding the keys")
    ap.add_argument("--accounts", default="",
                    help="comma list, one account name per key; "
                         "keys sharing a name share one ceiling")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--base-url", default=BASE)
    ap.add_argument("--seconds", type=float, default=75.0)
    ap.add_argument("--rpm", type=float, default=40.0,
                    help="requests per minute to pace at")
    ap.add_argument("--account-rpm", type=int, default=40)
    ap.add_argument("--account-rpd", type=int, default=100000)
    ap.add_argument("--data-dir", default="/tmp/key-smoke")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    args.requests = max(1, int(args.seconds * args.rpm / 60.0))
    os.makedirs(args.data_dir, exist_ok=True)
    result = asyncio.run(run(args))
    text = json.dumps(result, indent=2)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    ok = (result.get("served", 0) > 0
          and result.get("refused_all_busy", 0) == 0
          and result.get("failed", 0) == 0)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
