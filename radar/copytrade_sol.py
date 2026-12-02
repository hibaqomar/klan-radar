"""Copy-trade backtest on Solana (pump.fun graduates), strict time split.

1. Universe from chain: every pump.fun graduation (migration account) in the window – no
   GeckoTerminal survivorship list.
2. Train: early buyers of graduated coins -> candidates seen early in >= N graduates.
3. Read each candidate's full trade history (buys AND sells, every coin, also the losers).
   Drop bots (very high tx rate) and flippers (median hold < 30 min). Smart = profitable on
   their own round trips in train.
4. Test (later period, unseen): copy each smart wallet's buys with a delay and sell when they
   first sell (also delayed). Prices come from the coin's own on-chain swaps; fee+slippage
   both ways. Compared with copying the non-smart candidates the same way (same selection
   pool = honest control), plus a ">= 2 smart wallets in the same coin" signal.
"""
from __future__ import annotations

import random
import statistics
import time
from collections import defaultdict

from . import sol_raw

MIGRATION = "39azUYFWPz3VHgKCf3VChUwbpURdCHRxjWVowf5jUJjg"   # pump.fun migration account
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
WSOL = "So11111111111111111111111111111111111111112"
STABLE = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}
SKIP = {WSOL} | STABLE


# ---------- pure parsing ----------

def _programs(tx: dict) -> set[str]:
    msg = (tx.get("transaction") or {}).get("message") or {}
    return {ix.get("programId") for ix in msg.get("instructions") or [] if ix.get("programId")}


def graduated_mints(txs: list[dict]) -> dict[str, int]:
    """mint -> graduation time, from migration-account transactions."""
    out: dict[str, int] = {}
    for tx in txs:
        if not sol_raw.ok(tx) or PUMP not in _programs(tx):
            continue
        for (_, m), v in sol_raw.balance_deltas(tx).items():
            if m not in SKIP and v:
                out.setdefault(m, sol_raw.tx_time(tx))
    return out


def _sol_of(tx: dict, owner: str, d: dict) -> float:
    return sol_raw.sol_delta(tx, owner) + d.get((owner, WSOL), 0.0)


def wallet_trades(tx: dict, wallet: str) -> list[tuple]:
    """[(ts, mint, side, tokens, sol)] for a single-token SOL swap by `wallet`."""
    if not sol_raw.ok(tx):
        return []
    d = sol_raw.balance_deltas(tx)
    toks = [(m, v) for (o, m), v in d.items() if o == wallet and m not in SKIP and v]
    if len(toks) != 1:
        return []
    m, tok = toks[0]
    sol = _sol_of(tx, wallet, d)
    if tok > 0 and sol < -0.0005:
        return [(sol_raw.tx_time(tx), m, "buy", tok, -sol)]
    if tok < 0 and sol > 0.0005:
        return [(sol_raw.tx_time(tx), m, "sell", -tok, sol)]
    return []


def swap_price(tx: dict, mint: str) -> float | None:
    """SOL per token in this tx (median over traders whose token and SOL moved opposite ways)."""
    if not sol_raw.ok(tx):
        return None
    d = sol_raw.balance_deltas(tx)
    ps = []
    for (o, m), v in d.items():
        if m != mint or not v:
            continue
        s = _sol_of(tx, o, d)
        if abs(s) > 0.001 and (s > 0) != (v > 0):
            ps.append(abs(s) / abs(v))
    return statistics.median(ps) if ps else None


def big_buyers(txs: list[dict], mint: str, min_sol: float) -> set[str]:
    """Owners who bought `mint` paying >= min_sol SOL in one transaction."""
    out = set()
    for tx in txs:
        if not sol_raw.ok(tx):
            continue
        d = sol_raw.balance_deltas(tx)
        for (o, m), v in d.items():
            if m == mint and v > 0 and -_sol_of(tx, o, d) >= min_sol:
                out.add(o)
    return out


def round_trips(trades: list[tuple], min_sol: float = 0.05) -> list[dict]:
    """Per coin: first buy, first sell after it (= exit signal), own SOL in/out."""
    by: dict[str, list] = defaultdict(list)
    for t in sorted(trades):
        by[t[1]].append(t)
    out = []
    for m, ts in by.items():
        buys = [t for t in ts if t[2] == "buy"]
        if not buys:
            continue
        b0 = buys[0][0]
        sells = [t for t in ts if t[2] == "sell" and t[0] > b0]
        first_sell = sells[0][0] if sells else None
        sol_in = sum(t[4] for t in buys if first_sell is None or t[0] <= first_sell)
        if sol_in < min_sol:
            continue
        out.append({"mint": m, "buy": b0, "sell": first_sell, "sol_in": sol_in,
                    "sol_out": sum(t[4] for t in sells)})
    return out


def is_bot(txs: list[dict], limit: int, max_per_day: float) -> bool:
    if len(txs) < limit:
        return False
    ts = [sol_raw.tx_time(t) for t in txs]
    days = max((max(ts) - min(ts)) / 86400, 1e-3)
    return len(txs) / days > max_per_day


def summarize(rets: list[float]) -> dict:
    if not rets:
        return {"n": 0}
    return {"n": len(rets), "median": statistics.median(rets), "mean": statistics.fmean(rets),
            "win": sum(r > 0 for r in rets) / len(rets), "2x": sum(r >= 1 for r in rets) / len(rets),
            "minus50": sum(r <= -0.5 for r in rets) / len(rets)}


def net(entry: float, exit_: float, fee: float, slip: float) -> float:
    k = (1 - fee / 100) * (1 - slip / 100)
    return exit_ / entry * k * k - 1


# ---------- run ----------

def run(cfg: dict, key: str, log=print, helius=None) -> dict:
    r = cfg["copytrade"]
    fee, slip = float(cfg["costs"]["fee_pct"]), float(cfg["costs"]["slippage_pct"])
    h = helius or sol_raw.Helius(key)
    rng = random.Random(int(r.get("seed", 7)))
    now = int(time.time())
    start = now - int(r["days_total"]) * 86400
    split = now - int(r["test_days"]) * 86400
    test_end = now - int(r.get("horizon_h", 24)) * 3600
    delay_in, delay_out = int(r["entry_delay_s"]), int(r["exit_delay_s"])
    horizon = int(r.get("horizon_h", 24)) * 3600
    min_hold = int(r["min_hold_min"]) * 60

    # 1. universe from chain (train part only is needed for wallet discovery)
    grads: dict[str, int] = {}
    t = start
    while t < split:
        txs = h.history(MIGRATION, oldest_first=True, limit=int(r.get("grad_txs_per_day", 3000)), gte=t, lte=min(t + 86400, split))
        grads.update(graduated_mints(txs))
        t += 86400
    log(f"universe: {len(grads)} pump.fun graduations in train window ({r['days_total'] - r['test_days']} days)")

    # 2. early buyers of a random sample of graduates
    sample = rng.sample(sorted(grads), min(len(grads), int(r["sample_train_coins"])))
    hits: dict[str, set] = defaultdict(set)
    for m in sample:
        try:
            first = h.history(m, oldest_first=True, limit=1)
            if not first:
                continue
            launch = sol_raw.tx_time(first[0])
            lo, hi = launch + int(r["buyer_from_min"]) * 60, launch + int(r["buyer_to_min"]) * 60
            txs = h.history(m, oldest_first=True, limit=int(r["early_txs"]), gte=lo, lte=hi)
        except Exception as e:
            log(f"history failed {m[:8]}: {str(e)[:100]}")
            continue
        for w in big_buyers(txs, m, float(r["min_buy_sol"])):
            hits[w].add(m)
    pool = [w for w, s in hits.items() if len(s) >= int(r["min_coin_hits"])]
    rng.shuffle(pool)                      # random sample, then repeat buyers first
    cands = sorted(pool[: int(r["max_candidates"]) * 3], key=lambda w: -len(hits[w]))[: int(r["max_candidates"])]
    log(f"early buyers in {len(sample)} graduates: {len(hits)} wallets, {len(cands)} early in >= {r['min_coin_hits']}")

    # 3. full trade history per candidate
    trips: dict[str, list] = {}
    bots = flippers = 0
    diag = []
    lim = int(r["wallet_txs"])
    for w in cands:
        try:
            # train and test read separately: active wallets fill `lim` in a day or two
            tr_txs = h.history(w, oldest_first=False, limit=lim, gte=start, lte=split)
            te_txs = h.history(w, oldest_first=False, limit=lim, gte=split - horizon, lte=now)
        except Exception as e:
            log(f"wallet failed {w[:8]}: {str(e)[:100]}")
            continue
        seen_sig = set()
        txs = []
        for t_ in tr_txs + te_txs:
            sig = ((t_.get("transaction") or {}).get("signatures") or [None])[0]
            if sig and sig in seen_sig:
                continue
            seen_sig.add(sig)
            txs.append(t_)
        if is_bot(tr_txs, lim, float(r["bot_tx_per_day"])) or is_bot(te_txs, lim, float(r["bot_tx_per_day"])):
            bots += 1
            continue
        tr = [x for tx in txs for x in wallet_trades(tx, w)]
        rt = round_trips(tr, float(r["min_sol"]))
        holds = [x["sell"] - x["buy"] for x in rt if x["sell"] and x["buy"] < split]
        if holds and statistics.median(holds) < min_hold:
            flippers += 1
            continue
        trips[w] = rt
        diag.append((len(tr_txs), len(te_txs), sum(x[2] == "buy" for x in tr), sum(x[2] == "sell" for x in tr), len(rt)))
    if diag:
        log("kept wallets (train txs, test txs, buys, sells, trips) median: "
            f"{[statistics.median(x[i] for x in diag) for i in range(5)]}, sample {diag[:8]}")
    log(f"{len(trips)} wallets kept ({bots} bots, {flippers} flippers with median hold < {r['min_hold_min']} min)")

    # smart = profitable on own closed train trips
    smart, train_stats = [], {}
    for w, rt in trips.items():
        tr = [x for x in rt if x["buy"] < split - horizon]
        closed = [x for x in tr if x["sell"]]
        if len(tr) < int(r["min_train_trips"]):
            continue
        own = [x["sol_out"] / x["sol_in"] - 1 for x in tr]          # unsold = -100 % (conservative)
        roi = sum(x["sol_out"] for x in tr) / sum(x["sol_in"] for x in tr) - 1
        win = sum(o > 0 for o in own) / len(own)
        train_stats[w] = {"trips": len(tr), "closed": len(closed), "win": win, "roi": roi,
                          "early_in": len(hits[w])}
        if win >= float(r["min_train_win"]) and roi >= float(r["min_train_roi"]):
            smart.append(w)
    log(f"smart wallets: {len(smart)} of {len(train_stats)} with >= {r['min_train_trips']} train trips")

    # 4. test: copy with delayed on-chain prices
    pcache: dict = {}

    def price_at(mint: str, ts: int):
        k = (mint, ts // 30)
        if k not in pcache:
            p = None
            try:
                for tx in h.history(mint, oldest_first=True, limit=10, gte=ts, lte=ts + 3600):
                    p = swap_price(tx, mint)
                    if p:
                        break
            except Exception:
                p = None
            pcache[k] = p
        return pcache[k]

    detail: list = []

    def copy(mint: str, buy_ts: int, sell_ts: int | None):
        e = price_at(mint, buy_ts + delay_in)
        if not e:
            return None
        if sell_ts is None or sell_ts - buy_ts > horizon:
            sell_ts = buy_ts + horizon
        x = price_at(mint, sell_ts + delay_out)
        v = net(e, x, fee, slip) if x else -1.0          # no trades for 1 h = dead coin
        detail.append({"mint": mint, "buy": buy_ts, "sell": sell_ts, "entry": e, "exit": x, "ret": v})
        return v

    def test_trips(w):
        tt = [x for x in trips[w] if split <= x["buy"] <= test_end]
        return tt[: int(r["max_test_copies_per_wallet"])]

    res_smart, per_wallet = [], {}
    for w in smart:
        rs = [v for x in test_trips(w) if (v := copy(x["mint"], x["buy"], x["sell"])) is not None]
        per_wallet[w] = summarize(rs)
        res_smart += rs
    others = [w for w in trips if w not in smart and w in train_stats]
    base_w = rng.sample(others, min(len(others), int(r["baseline_wallets"])))
    res_base = []
    for w in base_w:
        res_base += [v for x in test_trips(w)[:10] if (v := copy(x["mint"], x["buy"], x["sell"])) is not None]

    # >= k smart wallets in the same coin within the window
    by_mint = defaultdict(list)
    for w in smart:
        for x in test_trips(w):
            by_mint[x["mint"]].append(x)
    by_k = {}
    for k in r["k_values"]:
        rs = []
        for m, xs in by_mint.items():
            xs = sorted(xs, key=lambda x: x["buy"])
            for i in range(len(xs) - k + 1):
                if xs[i + k - 1]["buy"] - xs[i]["buy"] <= int(r["signal_window_min"]) * 60:
                    sells = [x["sell"] for x in xs[: i + k] if x["sell"]]
                    v = copy(m, xs[i + k - 1]["buy"], min(sells) if sells else None)
                    if v is not None:
                        rs.append(v)
                    break
        by_k[str(k)] = summarize(rs)

    debug = []
    for d_ in detail[:4]:
        for tag, ts_ in (("entry", d_["buy"] + delay_in), ("exit", d_["sell"] + delay_out)):
            try:
                raw = h.history(d_["mint"], oldest_first=True, limit=3, gte=ts_, lte=ts_ + 3600)
            except Exception:
                raw = []
            debug.append({"mint": d_["mint"], "tag": tag, "ts": ts_,
                          "txs": [{"blockTime": t_.get("blockTime"), "meta": {k: (t_.get("meta") or {}).get(k) for k in
                                   ("err", "preBalances", "postBalances", "preTokenBalances", "postTokenBalances")},
                                   "keys": [k.get("pubkey") if isinstance(k, dict) else k for k in
                                            (((t_.get("transaction") or {}).get("message") or {}).get("accountKeys") or [])]}
                                  for t_ in raw]})
    out = {"smart": smart, "copy_detail": detail[:200], "debug_txs": debug, "train_stats": train_stats, "per_wallet_test": per_wallet,
           "copy_smart": summarize(res_smart), "copy_baseline": summarize(res_base), "by_k": by_k,
           "credits": h.credits}
    log(f"TEST copy smart wallets: {out['copy_smart']}")
    log(f"TEST copy other early buyers (control): {out['copy_baseline']}")
    for k, v in by_k.items():
        log(f"TEST >= {k} smart wallets in same coin: {v}")
    pos = sum(1 for v in per_wallet.values() if v.get("n", 0) >= 3 and v["median"] > 0)
    log(f"smart wallets with >= 3 test copies and positive median: {pos} of {sum(1 for v in per_wallet.values() if v.get('n', 0) >= 3)}")
    log(f"Helius credits ≈ {h.credits}")
    return out
