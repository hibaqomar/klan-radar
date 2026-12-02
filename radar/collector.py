"""Forward data collection for an honest Solana test (no survivorship bias).

Every run (every 6 h in GitHub Actions):
  1. register new Solana pools from GeckoTerminal (new_pools) – winners AND losers
  2. for young coins, store the first buyers (wallet, time) while it is still cheap to read
  3. for coins older than ~26 h, store the price path for the first 24 h (from 15-min candles)
After 1–2 weeks `analyze()` splits the coins by launch time: early half = find wallets whose
early buys keep turning into winners; late half = test whether their buying predicts winners.
"""
from __future__ import annotations

import calendar
import time
from collections import defaultdict

from radar import sol_raw
from radar.research import net
from radar.research_sol import CANDLE, Gecko, candles


def _ts(iso: str) -> int:
    return calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))


def collect(u: dict, g: Gecko, h: sol_raw.Helius, cfg: dict, now: int | None = None, log=print) -> dict:
    c = cfg["collect"]
    now = now or int(time.time())
    pools = u.setdefault("pools", {})
    new = 0
    for p in range(1, int(c["new_pool_pages"]) + 1):
        j = g.get("/networks/solana/new_pools", {"page": p})
        for d in j.get("data") or []:
            a = d["attributes"]
            mint = (d["relationships"]["base_token"]["data"]["id"] or "").split("_", 1)[-1]
            if not mint or mint in pools or mint in set(cfg.get("quote_mints") or []):
                continue
            pools[mint] = {"pool": a["address"], "created": _ts(a["pool_created_at"]), "found": now,
                           "fdv_found": float(a.get("fdv_usd") or 0), "name": a.get("name")}
            new += 1
        if not j.get("data"):
            break

    # early buyers for young coins (cheap while they have few transactions)
    todo = [m for m, p in pools.items() if "early" not in p and now - p["created"] <= int(c["early_max_age_h"]) * 3600]
    done_e = 0
    for m in todo[: int(c["max_early_per_run"])]:
        try:
            txs = h.history(m, oldest_first=True, limit=int(c["early_txs"]))
        except Exception as e:
            log(f"[early] {m[:6]}…: {e}")
            continue
        q = set(cfg.get("quote_mints") or [])
        first: dict[str, int] = {}
        for tx in sorted((t for t in txs if sol_raw.ok(t)), key=sol_raw.tx_time):
            for (o, mm), v in sol_raw.balance_deltas(tx).items():
                if mm == m and v > 0 and o not in first:
                    first[o] = sol_raw.tx_time(tx)
        early = sol_raw.early_buyers_from_txs(txs, m, int(c["early_first_n"]))
        pools[m]["early"] = [[w, first.get(w, 0)] for w in early]
        done_e += 1
    for m, p in pools.items():                           # too old to read buyers cheaply: keep coin, no buyers
        if "early" not in p and now - p["created"] > int(c["early_max_age_h"]) * 3600:
            p["early"] = None

    # price path for the first 24 h, once a coin is old enough
    # only coins with buyers are useful for the test (they also form the baseline)
    todo = [m for m, p in pools.items() if "path" not in p and p.get("early") and now - p["created"] >= 26 * 3600]
    done_p = 0
    for m in todo[: int(c["max_labels_per_run"])]:
        p = pools[m]
        cs = candles(g, p["pool"], p["created"] + 25 * 3600)
        cs = [x for x in cs if p["created"] - CANDLE <= x[0] <= p["created"] + 24 * 3600]
        # compact path: (seconds after launch, close) – every candle in the first 6 h, then hourly
        path = [[x[0] - p["created"], x[2]] for x in cs
                if x[0] - p["created"] <= 6 * 3600 or (x[0] - p["created"]) % 3600 < CANDLE]
        p["path"] = path
        done_p += 1
    msg = (f"collect: +{new} new coins (total {len(pools)}), early buyers for {done_e}, "
           f"price paths for {done_p}, Helius credits ≈ {h.credits}")
    log(msg)
    u.setdefault("runs", []).append({"ts": now, "msg": msg})
    u["runs"] = u["runs"][-200:]
    return u


# ---------------- analysis (pure) ----------------
def price_at(path: list, sec: int) -> float | None:
    last = None
    for t, c in path:
        if t <= sec:
            last = c
        else:
            break
    return last


def outcome(path: list, entry_sec: int, cost: tuple[float, float]) -> dict | None:
    p0 = price_at(path, entry_sec)
    if not p0:
        return None
    later = [c for t, c in path if t > entry_sec]
    peak = max(later) / p0 if later else 1.0
    p24 = price_at(path, 24 * 3600) or p0
    p1 = price_at(path, entry_sec + 3600) or p0
    return {"peak": peak, "1h": net(p1 / p0, *cost), "24h": net(p24 / p0, *cost)}


def analyze(u: dict, cfg: dict) -> dict:
    a = cfg["collect"]
    cost = (float(cfg["costs"]["fee_pct"]), float(cfg["costs"]["slippage_pct"]))
    coins = sorted(((m, p) for m, p in u.get("pools", {}).items() if p.get("early") and p.get("path")),
                   key=lambda x: x[1]["created"])
    if len(coins) < int(a["min_coins"]):
        return {"ready": False, "coins": len(coins), "need": int(a["min_coins"])}
    cut = int(len(coins) * float(a["train_share"]))
    train, test = coins[:cut], coins[cut:]
    win_x = float(a["winner_peak_x"])

    def is_win(p):
        o = outcome(p["path"], 300, cost)            # from 5 min after launch
        return bool(o and o["peak"] >= win_x)

    base_rate = sum(is_win(p) for _, p in train) / max(len(train), 1)
    seen: dict[str, list[bool]] = defaultdict(list)
    for _, p in train:
        w8 = is_win(p)
        for w, _t in p["early"]:
            seen[w].append(w8)
    smart = {w for w, xs in seen.items()
             if len(xs) >= int(a["min_wallet_coins"]) and sum(xs) / len(xs) >= base_rate * float(a["lift"])
             and sum(xs) >= 2}

    res = {"ready": True, "coins": len(coins), "train": len(train), "test": len(test),
           "base_rate": base_rate, "smart": sorted(smart), "by_k": {}}
    for k in a["k_values"]:
        rows, wins = [], 0
        for _, p in test:
            ts = sorted(t for w, t in p["early"] if w in smart and t)
            if len(ts) < int(k):
                continue
            entry = ts[int(k) - 1] - p["created"] + int(a["entry_delay_s"])
            o = outcome(p["path"], entry, cost)
            if o:
                rows.append(o)
                wins += o["peak"] >= win_x
        xs = sorted(r["24h"] for r in rows)
        res["by_k"][str(k)] = {"signals": len(rows), "hit_peak": wins / len(rows) if rows else None,
                               "median_24h": xs[len(xs) // 2] if xs else None,
                               "mean_24h": sum(xs) / len(xs) if xs else None}
    allr = [outcome(p["path"], 300, cost) for _, p in test]
    allr = [r for r in allr if r]
    xs = sorted(r["24h"] for r in allr)
    res["baseline_test"] = {"n": len(allr), "hit_peak": sum(r["peak"] >= win_x for r in allr) / max(len(allr), 1),
                            "median_24h": xs[len(xs) // 2] if xs else None,
                            "mean_24h": sum(xs) / len(xs) if xs else None}
    return res
