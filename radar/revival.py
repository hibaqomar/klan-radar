"""'Dormant coin wakes up' data: hourly candles for an UNBIASED sample of older pump.fun graduates.

Universe = graduations 20-90 days ago read from chain (includes every coin that later died).
Per coin: pool via DexScreener, hourly candles (last ~41 days) via GeckoTerminal. Resumable.
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import requests

from . import sol_raw
from .copytrade_sol import MIGRATION, graduated_mints
from .research_sol import Gecko


def _log(m):
    print(m, flush=True)


def dex_pool(mint):
    try:
        ps = requests.get(f"https://api.dexscreener.com/token-pairs/v1/solana/{mint}", timeout=20).json()
    except Exception:
        return None
    ps = [p for p in ps if p.get("dexId") == "pumpswap"] or ps
    ps.sort(key=lambda p: -((p.get("liquidity") or {}).get("usd") or 0))
    return ps[0]["pairAddress"] if ps else None


def run(cfg: dict, key: str, log=_log, path="data/revival.json"):
    r = cfg["revival"]
    p = Path(path)
    data = json.loads(p.read_text()) if p.exists() else {"coins": {}}
    t_end = time.time() + float(r.get("budget_min", 280)) * 60
    if not data.get("universe"):
        h = sol_raw.Helius(key)
        now = int(time.time())
        grads = {}
        days = list(range(int(r["min_age_days"]), int(r["max_age_days"]), int(r["day_step"])))
        for d in days:
            t = now - d * 86400
            try:
                grads.update(graduated_mints(h.history(MIGRATION, oldest_first=True, limit=3000, gte=t, lte=t + 86400)))
            except Exception as e:
                log(f"day -{d}: {str(e)[:80]}")
        rng = random.Random(int(r.get("seed", 5)))
        keys = rng.sample(sorted(grads), min(len(grads), int(r["sample"])))
        data["universe"] = {m: grads[m] for m in keys}
        log(f"universe: {len(grads)} graduations on {len(days)} days -> sample {len(keys)}; credits {h.credits}")
        p.write_text(json.dumps(data))
    g = Gecko(pause=2.1)
    for i, (m, grad) in enumerate(data["universe"].items()):
        if m in data["coins"]:
            continue
        if time.time() > t_end:
            log("time budget reached – saving, run again to continue")
            break
        pool = dex_pool(m)
        if not pool:
            data["coins"][m] = {"grad": grad, "pool": None, "candles": []}
            continue
        try:
            j = g.get(f"/networks/solana/pools/{pool}/ohlcv/hour", {"aggregate": 1, "limit": 1000, "currency": "usd"})
            cs = sorted((((j.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or [])
        except Exception as e:
            log(f"{m[:8]}: {str(e)[:80]}")
            continue
        data["coins"][m] = {"grad": grad, "pool": pool, "candles": cs}
        if len(data["coins"]) % 50 == 0:
            p.write_text(json.dumps(data))
            log(f"{len(data['coins'])}/{len(data['universe'])} coins (gecko calls {g.calls}, 429s {g.throttled})")
    p.write_text(json.dumps(data))
    log(f"done: {len(data['coins'])}/{len(data['universe'])}")
