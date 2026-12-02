"""Probe: PumpSwap pool prices from reserves vs GeckoTerminal candles for a few graduations."""
import time
import requests
from . import sol_raw, pumpswap
from .copytrade_sol import MIGRATION


def gecko_close(pool, ts):
    try:
        j = requests.get(f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pool}/ohlcv/minute",
                         params={"aggregate": 15, "before_timestamp": ts + 900, "limit": 2, "currency": "token"},
                         timeout=30).json()
        rows = j["data"]["attributes"]["ohlcv_list"]
        return sorted(rows)[-1][4] if rows else None
    except Exception as e:
        return f"err {str(e)[:40]}"


def run(key: str, log=print):
    h = sol_raw.Helius(key)
    g0 = int(time.time()) - 3 * 86400
    txs = h.history(MIGRATION, oldest_first=True, limit=200, gte=g0, lte=g0 + 3600)
    pools = pumpswap.graduation_pools(txs)
    log(f"{len(txs)} migration txs -> {len(pools)} (mint, pool)")
    for m, (g, pool) in list(pools.items())[:6]:
        line = [m[:6], pool[:6]]
        for name, off in (("+1m", 60), ("+1h", 3600), ("+6h", 6 * 3600), ("+24h", 86400)):
            p, t = pumpswap.pool_price(h, pool, m, g + off)
            line.append(f"{name}: res={p} gecko={gecko_close(pool, t or g + off)}")
            time.sleep(2.1)
        log(" | ".join(line))
    log(f"credits≈{h.credits}")
