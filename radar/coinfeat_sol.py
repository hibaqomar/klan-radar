"""Collect coin-level features at pump.fun graduation + price outcomes (for pattern search).

Per graduated coin (from chain, no survivorship list):
  features known AT graduation (launch speed, bundling, creator behaviour, buy pressure ...)
  prices: entry = first swap >= graduation + 60 s; then +1 h, +6 h, +24 h after entry.
Raw rows are saved; analysis (strict train/test split) runs offline on the saved file.
"""
from __future__ import annotations

import random
import statistics
import time
from collections import Counter, defaultdict

from . import sol_raw
from .copytrade_sol import MIGRATION, SKIP, _sol_of, graduated_mints, swap_price

SUPPLY = 1e9


def _keys(tx):
    return [k.get("pubkey") if isinstance(k, dict) else k
            for k in (((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or [])]


def flows(txs: list[dict], mint: str):
    """[(ts, owner, tokens(+buy/-sell), sol(+received/-paid))] excluding pool-like owners."""
    rows, cnt = [], Counter()
    for tx in txs:
        if not sol_raw.ok(tx):
            continue
        d = sol_raw.balance_deltas(tx)
        for (o, m), v in d.items():
            if m == mint and v:
                cnt[o] += 1
                rows.append((sol_raw.tx_time(tx), o, v, _sol_of(tx, o, d)))
    n = max(len(txs), 1)
    pools = {o for o, c in cnt.items() if c >= max(2, 0.3 * n)}
    return [r for r in rows if r[1] not in pools]


def features(early: list[dict], pre: list[dict], mint: str, grad: int) -> dict:
    launch = sol_raw.tx_time(early[0])
    creator = (_keys(early[0]) or [None])[0]
    ef = flows(early, mint)
    pf = flows(pre, mint)
    buys = [r for r in pf if r[2] > 0 and r[3] < -0.001]
    sells = [r for r in pf if r[2] < 0 and r[3] > 0.001]
    buy_sol = sum(-r[3] for r in buys)
    sell_sol = sum(r[3] for r in sells)
    per_buyer = defaultdict(float)
    for r in buys:
        per_buyer[r[1]] += -r[3]
    e_buys = [r for r in ef if r[2] > 0 and r[3] < -0.001]
    first5 = sum(r[2] for r in e_buys if r[0] - launch <= 5)
    creator_buy = sum(r[2] for r in ef if r[1] == creator and r[2] > 0)
    ets = [sol_raw.tx_time(t) for t in early]
    pts = [sol_raw.tx_time(t) for t in pre]
    return {
        "ttg_min": (grad - launch) / 60,
        "early_buyers_60s": len({r[1] for r in e_buys if r[0] - launch <= 60}),
        "bundle_pct": first5 / SUPPLY * 100,
        "creator_buy_pct": creator_buy / SUPPLY * 100,
        "early100_span_s": (max(ets) - min(ets)) if ets else None,
        "creator_sold": any(r[1] == creator and r[2] < 0 for r in ef + pf),
        "pre_span_s": (max(pts) - min(pts)) if pts else None,
        "pre_buyers": len(per_buyer),
        "pre_sellers": len({r[1] for r in sells}),
        "buy_ratio": buy_sol / (buy_sol + sell_sol) if buy_sol + sell_sol else None,
        "pre_buy_sol": buy_sol,
        "top_buyer_share": max(per_buyer.values()) / buy_sol if buy_sol else None,
        "big_buy_share": sum(-r[3] for r in buys if -r[3] >= 1) / buy_sol if buy_sol else None,
        "median_buy_sol": statistics.median([-r[3] for r in buys]) if buys else None,
        "hour_utc": time.gmtime(grad).tm_hour,
    }


def run(cfg: dict, key: str, log=print, helius=None) -> dict:
    r = cfg["coinfeat"]
    h = helius or sol_raw.Helius(key)
    rng = random.Random(int(r.get("seed", 11)))
    now = int(time.time())
    start, end = now - int(r["days_total"]) * 86400, now - 26 * 3600

    grads: dict[str, int] = {}
    t = start
    while t < end:
        try:
            grads.update(graduated_mints(h.history(MIGRATION, oldest_first=True, limit=3000,
                                                   gte=t, lte=min(t + 86400, end))))
        except Exception as e:
            log(f"graduation day {t} failed: {str(e)[:100]}")
        t += 86400
    log(f"{len(grads)} graduations between {time.strftime('%d.%m', time.gmtime(start))} and "
        f"{time.strftime('%d.%m', time.gmtime(end))}")
    sample = rng.sample(sorted(grads), min(len(grads), int(r["sample"])))

    def price_at(m, ts):
        for tx in h.history(m, oldest_first=True, limit=10, gte=ts, lte=ts + 3600):
            p = swap_price(tx, m)
            if p:
                return p, sol_raw.tx_time(tx)
        return None, None

    rows = []
    for i, m in enumerate(sample):
        g = grads[m]
        try:
            early = h.history(m, oldest_first=True, limit=100)
            if not early:
                continue
            pre = h.history(m, oldest_first=False, limit=int(r["pre_txs"]), gte=sol_raw.tx_time(early[0]), lte=g)
            f = features(early, pre, m, g)
            p0, t0 = price_at(m, g + int(r["entry_delay_s"]))
            if not p0:
                continue
            out = {}
            for name, sec in (("1h", 3600), ("6h", 6 * 3600), ("24h", 86400)):
                p, _ = price_at(m, t0 + sec)
                out[name] = p / p0 if p else 0.0        # no trades for 1 h after the mark = dead
            rows.append({"mint": m, "grad": g, "entry": p0, **f, **{f"x_{k}": v for k, v in out.items()}})
        except Exception as e:
            log(f"coin {m[:8]} failed: {str(e)[:100]}")
        if (i + 1) % 200 == 0:
            log(f"{i + 1}/{len(sample)} coins, credits ≈ {h.credits}")
    log(f"rows: {len(rows)}; Helius credits ≈ {h.credits}")
    return {"rows": rows, "credits": h.credits}
