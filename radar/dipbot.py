"""Data for testing the 'Grok desk' dip rule: 1-min candles for the first ~16 h after graduation,
for a random sample of pump.fun graduations 3-13 days ago (read from chain).
Pool via DexScreener (batch). NB: pairs DexScreener no longer lists are missing -> this biases
the sample TOWARD survivors, i.e. in the strategy's favour.
"""
from __future__ import annotations

import gzip
import json
import random
import time
from pathlib import Path

from . import sol_raw
from .copytrade_sol import MIGRATION, graduated_mints
from .research_sol import Gecko
from .revival import dex_pools_batch


def _log(m):
    print(m, flush=True)


def run(cfg: dict, key: str, log=_log):
    r = cfg["dipbot"]
    p = Path(r["path"])
    data = json.loads(gzip.decompress(p.read_bytes())) if p.exists() else {"coins": {}}

    def save():
        p.write_bytes(gzip.compress(json.dumps(data, separators=(",", ":")).encode(), 6))

    t_end = time.time() + float(r["budget_min"]) * 60
    if not data.get("universe"):
        h = sol_raw.Helius(key)
        now = int(time.time())
        grads = {}
        for d in range(int(r["min_age_days"]), int(r["max_age_days"])):
            t = now - d * 86400
            try:
                grads.update(graduated_mints(h.history(MIGRATION, oldest_first=True, limit=3000, gte=t, lte=t + 86400)))
            except Exception as e:
                log(f"day -{d}: {str(e)[:80]}")
        keys = random.Random(int(r["seed"])).sample(sorted(grads), min(len(grads), int(r["sample"])))
        data["universe"] = {m: grads[m] for m in keys}
        data["pools"] = dex_pools_batch(keys)
        log(f"{len(grads)} graduations -> sample {len(keys)}, DexScreener pair for {len(data['pools'])}; credits {h.credits}")
        save()
    g = Gecko(pause=2.1)
    n_new = 0
    for m, grad in data["universe"].items():
        if m in data["coins"]:
            continue
        if time.time() > t_end:
            log("time budget reached – saving, run again to continue")
            break
        pool = data["pools"].get(m)
        src = "dex"
        if not pool:                                 # DexScreener dropped it (often dead): ask Gecko
            try:
                d = g.get(f"/networks/solana/tokens/{m}/pools", {"page": 1}).get("data") or []
                pool = d[0]["attributes"]["address"] if d else None
                src = "gecko" if pool else "none"
            except Exception:
                pool, src = None, "none"
        cs = []
        if pool:
            try:
                j = g.get(f"/networks/solana/pools/{pool}/ohlcv/minute",
                          {"aggregate": int(r.get("aggregate", 1)), "limit": 1000, "before_timestamp": grad + 1000 * 60 * int(r.get("aggregate", 1)), "currency": "usd"})
                rows = (((j.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
                cs = sorted([int(x[0]), *(float(f"{v:.6g}") for v in x[1:6])] for x in rows if int(x[0]) >= grad - 120)
            except Exception as e:
                log(f"{m[:8]}: {str(e)[:80]}")
                continue
        data["coins"][m] = {"grad": grad, "pool": pool, "src": src, "candles": cs}
        n_new += 1
        if n_new % 50 == 0:
            save()
            log(f"{len(data['coins'])}/{len(data['universe'])} coins (gecko calls {g.calls}, 429s {g.throttled}), "
                f"file {p.stat().st_size / 1e6:.1f} MB")
    save()
    log(f"done: {len(data['coins'])}/{len(data['universe'])} coins, file {p.stat().st_size / 1e6:.1f} MB")
