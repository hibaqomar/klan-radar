"""Probe: can we list historical pump.fun graduations from chain (Helius), for any past window?"""
import os, time
from collections import Counter
from . import sol_raw

WSOL = "So11111111111111111111111111111111111111112"
SKIP = {WSOL, "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}
CANDIDATES = {"pumpfun-migration": "39azUYFWPz3VHgKCf3VChUwbpURdCHRxjWVowf5jUJjg"}


def run(key: str, log=print):
    h = sol_raw.Helius(key)
    now = int(time.time())
    for name, addr in CANDIDATES.items():
        for days_back in (5, 12):
            gte = now - days_back * 86400
            try:
                txs = h.history(addr, oldest_first=True, limit=300, gte=gte, lte=gte + 6 * 3600)
            except Exception as e:
                log(f"{name} {days_back}d: ERROR {str(e)[:200]}")
                continue
            mints, progs = Counter(), Counter()
            for tx in txs:
                for (_, m), dv in sol_raw.balance_deltas(tx).items():
                    if m not in SKIP and abs(dv) > 0:
                        mints[m] += 1
                msg = (tx.get("transaction") or {}).get("message") or {}
                for ix in msg.get("instructions") or []:
                    progs[ix.get("programId") or "?"] += 1
            ts = [sol_raw.tx_time(t) for t in txs]
            span = (max(ts) - min(ts)) / 3600 if ts else 0
            log(f"{name} {days_back}d back: {len(txs)} txs over {span:.1f}h, {len(mints)} distinct mints, "
                f"ok={sum(sol_raw.ok(t) for t in txs)}; top programs {progs.most_common(4)}; "
                f"sample mints {list(mints)[:5]}")
    log(f"gtfa={h.gtfa_ok} credits≈{h.credits}")
