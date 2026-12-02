"""Graduated pump.fun coins -> PumpSwap pool, and price from the pool's reserves (robust)."""
from __future__ import annotations

from . import sol_raw
from .copytrade_sol import PUMP, SKIP, WSOL


def _post(tx: dict) -> dict:
    out = {}
    for b in (tx.get("meta") or {}).get("postTokenBalances") or []:
        o, m = b.get("owner"), b.get("mint")
        if o and m:
            out[(o, m)] = out.get((o, m), 0.0) + float(((b.get("uiTokenAmount") or {}).get("uiAmount")) or 0)
    return out


def graduation_pools(txs: list[dict]) -> dict[str, tuple[int, str]]:
    """mint -> (graduation ts, pool owner) from migration-account txs."""
    out = {}
    for tx in txs:
        if not sol_raw.ok(tx):
            continue
        post = _post(tx)
        best = None
        for (o, m), v in post.items():
            if m in SKIP or v <= 0 or post.get((o, WSOL), 0) <= 0:
                continue
            if best is None or v > best[2]:
                best = (m, o, v)
        if best and best[0] not in out:
            out[best[0]] = (sol_raw.tx_time(tx), best[1])
    return out


def reserve_price(tx: dict, pool: str, mint: str) -> float | None:
    if not sol_raw.ok(tx):
        return None
    post = _post(tx)
    tok, sol = post.get((pool, mint), 0), post.get((pool, WSOL), 0)
    return sol / tok if tok > 0 and sol > 0 else None


def pool_price(h, pool: str, mint: str, ts: int, window: int = 3600):
    """(price, ts) of the first pool tx at/after ts within window; (None, None) if no trading."""
    for tx in h.history(pool, oldest_first=True, limit=5, gte=ts, lte=ts + window):
        p = reserve_price(tx, pool, mint)
        if p:
            return p, sol_raw.tx_time(tx)
    return None, None
