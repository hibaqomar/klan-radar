"""'Dormant coin wakes up' data: hourly candles for an UNBIASED sample of older pump.fun graduates.

Universe = graduations 20-90 days ago read from chain (includes every coin that later died).
Per coin: pool via DexScreener, hourly candles (last ~41 days) via GeckoTerminal. Resumable.
"""
from __future__ import annotations

import gzip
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


def dex_pools_batch(mints):
    """mint -> best pair address, 30 mints per DexScreener call (pairs DexScreener still lists)."""
    out = {}
    for i in range(0, len(mints), 30):
        chunk = mints[i:i + 30]
        for attempt in range(3):
            try:
                ps = requests.get("https://api.dexscreener.com/tokens/v1/solana/" + ",".join(chunk), timeout=30).json()
                break
            except Exception:
                time.sleep(5)
                ps = []
        for p in ps if isinstance(ps, list) else []:
            m = (p.get("baseToken") or {}).get("address")
            liq = (p.get("liquidity") or {}).get("usd") or 0
            if m in chunk and (m not in out or liq > out[m][1]):
                out[m] = (p["pairAddress"], liq)
        time.sleep(0.25)
    return {m: v[0] for m, v in out.items()}


def run(cfg: dict, key: str, log=_log, path=None):
    r = cfg["revival"]
    path = path or r.get("path", "data/revival.json")
    p = Path(path)
    gz = path.endswith(".gz")

    def load():
        return json.loads(gzip.decompress(p.read_bytes()) if gz else p.read_text())

    def save(d):
        b = json.dumps(d, separators=(",", ":")).encode()
        p.write_bytes(gzip.compress(b, 6) if gz else b)

    data = load() if p.exists() else {"coins": {}}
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
        if r.get("dex_batch"):
            pools = dex_pools_batch(keys)
            data["pools"] = pools
            log(f"DexScreener lists a pair for {len(pools)} of {len(keys)}")
        save(data)
    g = Gecko(pause=2.1)
    for i, (m, grad) in enumerate(data["universe"].items()):
        if m in data["coins"]:
            continue
        if time.time() > t_end:
            log("time budget reached – saving, run again to continue")
            break
        pool = data["pools"].get(m) if "pools" in data else dex_pool(m)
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
            save(data)
            log(f"{len(data['coins'])}/{len(data['universe'])} coins (gecko calls {g.calls}, 429s {g.throttled})")
    save(data)
    log(f"done: {len(data['coins'])}/{len(data['universe'])}")
