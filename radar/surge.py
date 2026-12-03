"""Collect hourly candles (with volume) for ESTABLISHED small/mid-cap pools on several chains,
for a 'sudden buying surge' backtest (analysis runs offline in analyze_surge.py).

Universe per chain: GeckoTerminal top pools by 24h volume (several pages) + any extra pools,
kept if pool age >= min_age_days and FDV within range, and base token is not a major/stable.
NB: the list is taken today, so coins that died earlier are missing (survivorship). The
analysis therefore compares surge entries with random entries in the SAME coins and period.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .research_sol import Gecko

MAJORS = {"WETH", "ETH", "WBTC", "BTC", "USDC", "USDT", "DAI", "WBNB", "BNB", "SOL", "WSOL", "CBBTC",
          "USDE", "FDUSD", "PYUSD", "EURC", "STETH", "WSTETH", "CBETH", "USD1", "USDS", "JITOSOL", "MSOL"}


def _log(m):
    print(m, flush=True)


def candidates(g, net, pages, min_age_days, fdv_min, fdv_max, now):
    out = {}
    for page in range(1, pages + 1):
        j = g.get(f"/networks/{net}/pools", {"page": page, "sort": "h24_volume_usd_desc", "include": "base_token"})
        for p in j.get("data") or []:
            a = p["attributes"]
            try:
                created = int(time.mktime(time.strptime(a["pool_created_at"][:19], "%Y-%m-%dT%H:%M:%S")))
            except Exception:
                continue
            fdv = float(a.get("fdv_usd") or 0)
            sym = (a.get("name") or "").split(" / ")[0].strip().upper()
            if sym in MAJORS or now - created < min_age_days * 86400 or not (fdv_min <= fdv <= fdv_max):
                continue
            out[a["address"]] = {"net": net, "name": a.get("name"), "fdv": fdv, "created": created,
                                 "liq": float(a.get("reserve_in_usd") or 0)}
    return out


def hourly(g, net, pool, limit=1000):
    j = g.get(f"/networks/{net}/pools/{pool}/ohlcv/hour",
              {"aggregate": 1, "limit": limit, "currency": "usd"})
    rows = ((j.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
    return sorted([int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])] for r in rows)


def run(cfg: dict, log=_log, path="data/surge-candles.json"):
    r = cfg["surge"]
    g = Gecko(pause=2.1)
    now = int(time.time())
    p = Path(path)
    data = json.loads(p.read_text()) if p.exists() else {"pools": {}}
    t_end = time.time() + float(r.get("budget_min", 280)) * 60
    for net in r["networks"]:
        if time.time() > t_end:
            break
        c = candidates(g, net, int(r["pages"]), int(r["min_age_days"]), float(r["fdv_min"]), float(r["fdv_max"]), now)
        for extra in r.get("extra_pools", {}).get(net, []):
            c.setdefault(extra, {"net": net, "name": "extra", "fdv": None, "created": None, "liq": None})
        log(f"{net}: {len(c)} candidate pools")
        for addr, meta in c.items():
            if time.time() > t_end:
                log("time budget reached – saving, run again to continue")
                break
            if addr in data["pools"]:
                continue
            try:
                cs = hourly(g, net, addr)
            except Exception as e:
                log(f"{addr[:10]}: {str(e)[:80]}")
                continue
            if len(cs) >= 200:
                data["pools"][addr] = {**meta, "candles": cs}
        p.write_text(json.dumps(data))
        log(f"saved {len(data['pools'])} pools (gecko calls {g.calls}, 429s {g.throttled})")
    return data
