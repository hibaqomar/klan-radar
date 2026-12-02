"""Solana backtest: do wallets that were early in past winners predict new winners?

Same strict time split as the Elysium study:
  TRAIN  winners (GeckoTerminal, FDV >= threshold, launched in the train window)
         -> early buyers of each (oldest transactions of the mint, via Helius)
         -> candidates early in >= 2 winners -> ALL their swaps in the train window scored
         -> smart wallets (enough buys, positive median, good hit rate)
  TEST   k smart wallets buy the same coin within the window -> enter after a delay
         -> score +1 h / +6 h / +24 h after costs, compare with random launches.
Prices come from GeckoTerminal 15-minute candles, so dead coins count too.
"""
from __future__ import annotations

import calendar
import random
import time
from collections import defaultdict

import requests

from radar import solana
from radar.research import net, pick_smart, signals, summarize

GECKO = "https://api.geckoterminal.com/api/v2"
CANDLE = 900          # 15-minute candles


class Gecko:
    def __init__(self, pause: float = 2.1):
        self.pause, self.last = pause, 0.0

    def get(self, path: str, params: dict | None = None) -> dict:
        for i in range(8):
            wait = self.pause - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            r = requests.get(GECKO + path, params=params, headers={"accept": "application/json"}, timeout=30)
            if r.status_code == 429:
                time.sleep(20)
                continue
            if r.status_code == 404:
                return {}
            r.raise_for_status()
            return r.json()
        return {}


def gecko_pools(g: Gecko, pages: int = 10) -> dict[str, dict]:
    """mint -> {pool, created, fdv} from several GeckoTerminal lists (top volume, tx count, new, trending)."""
    out: dict[str, dict] = {}

    def add(j):
        for p in j.get("data") or []:
            a = p["attributes"]
            mint = (p["relationships"]["base_token"]["data"]["id"] or "").split("_", 1)[-1]
            fdv = float(a.get("fdv_usd") or 0)
            created = a.get("pool_created_at")
            if not mint or not created:
                continue
            ts = calendar.timegm(time.strptime(created[:19], "%Y-%m-%dT%H:%M:%S"))
            if mint not in out or fdv > out[mint]["fdv"]:
                out[mint] = {"pool": a["address"], "created": ts, "fdv": fdv}

    for path, extra in (("/networks/solana/pools", {"sort": "h24_volume_usd_desc"}),
                        ("/networks/solana/pools", {"sort": "h24_tx_count_desc"}),
                        ("/networks/solana/trending_pools", {}),
                        ("/networks/solana/new_pools", {})):
        for p in range(1, pages + 1):
            j = g.get(path, {"page": p, **extra})
            if not j.get("data"):
                break
            add(j)
    return out


def candles(g: Gecko, pool: str, until_ts: int) -> list[tuple[int, float, float]]:
    """(ts, open, close) 15-min candles, oldest first, ~10 days back from until_ts."""
    j = g.get(f"/networks/solana/pools/{pool}/ohlcv/minute",
              {"aggregate": 15, "before_timestamp": until_ts, "limit": 1000, "currency": "usd"})
    rows = ((j.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
    return sorted((int(r[0]), float(r[1]), float(r[4])) for r in rows)


def price_after(cs, ts: int) -> float | None:
    """Open of the first candle starting at/after ts (realistic entry)."""
    for t, o, _ in cs:
        if t >= ts:
            return o
    return None


def price_at(cs, ts: int) -> float | None:
    """Close of the last fully finished candle before ts (= the price at ts; no trades = unchanged)."""
    last = None
    for t, _, c in cs:
        if t <= ts - CANDLE:
            last = c
        else:
            break
    return last


def score(cs, ts: int, horizons: dict[str, int], cost: tuple[float, float]) -> dict | None:
    p0 = price_after(cs, ts)
    if not p0:
        return None
    out = {}
    for name, sec in horizons.items():
        p1 = price_at(cs, ts + sec)
        out[name] = net((p1 if p1 is not None else p0) / p0, *cost)
    return out


def wallet_swaps(key: str, wallet: str, since: int, until: int, quote: set[str],
                 max_buys: int, page_limit: int = 100) -> tuple[list[tuple[str, str, int]], bool]:
    """(wallet, mint, ts) buys between since..until, newest-first pagination; (buys, is_bot)."""
    buys, before = [], None
    for _ in range(200):
        params = {"api-key": key, "limit": page_limit}
        if before:
            params["before"] = before
        r = requests.get(f"{solana.HELIUS_API}/v0/addresses/{wallet}/transactions", params=params, timeout=60)
        if r.status_code == 429:
            time.sleep(2)
            continue
        r.raise_for_status()
        txs = r.json() or []
        if not txs:
            break
        for tx in txs:
            ts = int(tx.get("timestamp") or 0)
            if since <= ts <= until:
                for m in solana.extract_buys(tx, wallet, quote):
                    buys.append((wallet, m, ts))
        if len(buys) > max_buys:
            return buys, True
        before = txs[-1].get("signature")
        if int(txs[-1].get("timestamp") or 0) < since:
            break
    return buys, False


def run(cfg: dict, key: str, log=print, gecko: Gecko | None = None) -> dict:
    r = cfg["research_solana"]
    g = gecko or Gecko()
    now = int(time.time())
    split = int(r["test_start_ts"])
    train_start = split - int(r["train_days"]) * 86400
    test_end = now - 86400
    H = {"1h": 3600, "6h": 6 * 3600, "24h": 86400}
    cost = (float(cfg["costs"]["fee_pct"]), float(cfg["costs"]["slippage_pct"]))
    quote = set(cfg.get("quote_mints") or [])

    pools = gecko_pools(g, int(r.get("gecko_pages", 10)))
    win = {m: p for m, p in pools.items() if p["fdv"] >= float(r["winner_min_fdv"])}
    train_w = [m for m, p in win.items() if train_start <= p["created"] < split - 86400]
    log(f"{len(pools)} pools seen, {len(win)} with FDV >= {r['winner_min_fdv']}, {len(train_w)} launched in train")

    hits: dict[str, set[str]] = defaultdict(set)
    skipped = 0
    for m in train_w:
        buyers = solana.early_buyers(key, m, want_txs=int(r["early_txs"]), max_pages=int(r["max_sig_pages"]))
        if buyers is None:
            skipped += 1
            continue
        for w in buyers[: int(r["early_first_n"])]:
            hits[w].add(m)
    cands = [w for w, s in hits.items() if len(s) >= 2]
    log(f"early buyers of {len(train_w) - skipped} winners ({skipped} too busy to scan); "
        f"{len(cands)} candidates early in >= 2")

    buys, bots = [], set()
    for w in cands:
        b, is_bot = wallet_swaps(key, w, train_start, test_end, quote, int(r["max_buys_per_wallet"]))
        if is_bot:
            bots.add(w)
        else:
            buys += b
    log(f"{len(buys)} buys from {len(cands) - len(bots)} wallets ({len(bots)} bots dropped)")

    # price history once per coin (GeckoTerminal), reused for every buy of that coin
    # 1000 x 15-min candles (~10 days) per request; fetch a new window only when a buy falls outside.
    cache: dict[str, dict] = {}

    def cs_for(mint: str, ts: int):
        c = cache.setdefault(mint, {"pool": pools.get(mint, {}).get("pool"), "rows": {}, "ranges": [], "looked": False})
        if not c["pool"] and not c["looked"]:
            c["looked"] = True
            d = g.get(f"/networks/solana/tokens/{mint}/pools", {"page": 1}).get("data") or []
            c["pool"] = d[0]["attributes"]["address"] if d else None
        if not c["pool"]:
            return []
        need_hi = ts + 86400 + 2 * CANDLE
        if not any(lo <= ts and need_hi <= hi for lo, hi in c["ranges"]):
            hi = min(need_hi + 3 * 86400, now)
            for row in candles(g, c["pool"], hi):
                c["rows"][row[0]] = row
            c["ranges"].append((hi - 1000 * CANDLE, hi))
        return sorted(c["rows"].values())

    per_wallet_cap = int(r["score_buys_per_wallet"])
    train_stats: dict[str, list] = defaultdict(list)
    seen = set()
    for w, m, ts in sorted(buys, key=lambda x: -x[2]):            # most recent train buys first
        if ts >= split or (w, m) in seen or len(train_stats[w]) >= per_wallet_cap:
            continue
        seen.add((w, m))
        s = score(cs_for(m, ts), ts, H, cost)
        if s:
            train_stats[w].append(s)
    smart = set(pick_smart(train_stats, int(r["min_train_buys"]), float(r["min_train_win"])))
    log(f"{len(smart)} smart wallets (of {len(train_stats)} scored)")

    test_buys = [x for x in buys if split <= x[2] <= test_end]
    res = {"train_winners": len(train_w), "candidates": len(cands), "bots": len(bots),
           "smart": sorted(smart), "by_k": {}}
    for k in r["k_values"]:
        sig = signals(test_buys, smart, int(k), int(r["signal_window_min"]) * 60)
        rows = [score(cs_for(m, ts), ts + int(r["entry_delay_s"]), H, cost) for m, ts, _ in sig]
        res["by_k"][str(k)] = {h: summarize(rows, h) for h in H} | {"signals": len(sig)}
        log(f"k={k}: {len(sig)} signals, 24h {res['by_k'][str(k)]['24h']}")

    rnd = random.Random(7)
    test_launch = [m for m, p in pools.items() if split <= p["created"] <= test_end]
    sample = rnd.sample(test_launch, min(int(r["baseline_sample"]), len(test_launch)))
    base = [score(cs_for(m, pools[m]["created"]), pools[m]["created"] + 600, H, cost) for m in sample]
    res["baseline_random_launch"] = {h: summarize(base, h) for h in H}
    log(f"baseline random launches 24h {res['baseline_random_launch']['24h']}")
    return res
