"""Price outcomes for data/coinfeat-solana.json rows from GeckoTerminal pool candles (no Helius).

entry = open of the first 1-min candle starting >= graduation + 60 s (realistic: buy right after).
value at horizon = last close at/before entry + horizon (a coin that stops trading keeps its last price).
Also peak (max high) and trough (min low) within 6 h, for take-profit / stop rules.
"""
from __future__ import annotations

import json
from pathlib import Path

from .research_sol import Gecko


def ohlcv(g, pool, tf, agg, before, limit=1000):
    j = g.get(f"/networks/solana/pools/{pool}/ohlcv/{tf}",
              {"aggregate": agg, "before_timestamp": before, "limit": limit, "currency": "usd"})
    rows = ((j.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
    return sorted((int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in rows)


def last_close(cs, ts):
    v = None
    for t, o, hi, lo, c in cs:
        if t <= ts:
            v = c
        else:
            break
    return v


def dex_pool(mint):
    import requests
    try:
        ps = requests.get(f"https://api.dexscreener.com/token-pairs/v1/solana/{mint}", timeout=20).json()
        ps = [p for p in ps if p.get("dexId") == "pumpswap"] or ps
        ps.sort(key=lambda p: -((p.get("liquidity") or {}).get("usd") or 0))
        return ps[0]["pairAddress"] if ps else None
    except Exception:
        return None


def outcome(g, mint, grad):
    pool = dex_pool(mint)                                # DexScreener: separate, generous rate limit
    if not pool:
        d = g.get(f"/networks/solana/tokens/{mint}/pools", {"page": 1}).get("data") or []
        if not d:
            return None
        pool = d[0]["attributes"]["address"]             # Gecko lists the most liquid pool first
    m1 = ohlcv(g, pool, "minute", 1, grad + 1000 * 60)   # first ~16.7 h, 1-min
    m1 = [c for c in m1 if c[0] >= grad - 120]
    first = next((c for c in m1 if c[0] >= grad + 60), None)
    if not first:
        return None
    t0, p0 = first[0], first[1]
    m15 = ohlcv(g, pool, "minute", 15, t0 + 26 * 3600, 120)
    six = [c for c in m1 if t0 <= c[0] <= t0 + 6 * 3600]
    out = {"pool": pool, "entry_ts": t0, "entry_usd": p0,
           "x_1h": (last_close(m1, t0 + 3600) or p0) / p0,
           "x_6h": (last_close(m1, t0 + 6 * 3600) or p0) / p0,
           "x_24h": (last_close(m15, t0 + 86400) or last_close(m1, t0 + 6 * 3600) or p0) / p0,
           "peak_6h": max(c[2] for c in six) / p0 if six else 1.0,
           "trough_6h": min(c[3] for c in six) / p0 if six else 1.0}
    # first time the peak reached 2x / trough hit 0.5x (minutes) for TP/SL simulation
    for name, cond in (("min_to_2x", lambda c: c[2] >= 2 * p0), ("min_to_half", lambda c: c[3] <= 0.5 * p0)):
        hit = next((c for c in six if cond(c)), None)
        out[name] = (hit[0] - t0) / 60 if hit else None
    return out


def _log(m):
    print(m, flush=True)


def run(log=_log, path="data/coinfeat-solana.json", budget_min: float | None = None):
    """Resumable: rows already tried are skipped; stops before the job timeout so the
    workflow's save step still commits the progress."""
    import os
    import time
    budget_min = budget_min or float(os.environ.get("COINFEAT_BUDGET_MIN", 280))
    t_start = time.time()
    t_end = t_start + budget_min * 60
    data = json.loads(Path(path).read_text())
    g = Gecko(pause=2.1)
    done = 0
    for i, r in enumerate(data["rows"]):
        if r.get("src") in ("gecko", "none"):
            continue
        if time.time() > t_end:
            log("time budget reached – saving progress, run again to continue")
            break
        try:
            o = outcome(g, r["mint"], r["grad"])
        except Exception as e:
            log(f"{r['mint'][:8]}: {str(e)[:80]}")
            o = None
        if o:
            r.update(o)
            r["src"] = "gecko"
            done += 1
        else:
            r["src"] = "none"
        if (i + 1) % 20 == 0:
            log(f"{i + 1}/{len(data['rows'])} coins, {done} with Gecko prices, "
                f"{(time.time() - t_start) / 60:.1f} min, gecko calls {g.calls}, 429s {g.throttled}")
            Path(path).write_text(json.dumps(data))
    Path(path).write_text(json.dumps(data))
    log(f"done: {done} of {len(data['rows'])} coins with Gecko prices")
