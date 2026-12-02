"""Backtest: do 'smart' early-buyer wallets predict winners on a Uniswap-v4 launchpad chain (Elysium)?

Everything is read on-chain, so dead coins count too (no survivorship bias):
  * every pool is created by an Initialize event on the PoolManager (pool id, token, quote)
  * every buy is a Transfer of the token FROM the PoolManager TO the buyer
  * every swap logs the pool's tick, and price = 1.0001^tick, so a return is 1.0001^(tick_b - tick_a)

Method (strict time split, so the test period is never seen while picking wallets):
  TRAIN  1. winners = coins launched in the train period that got big (GeckoTerminal FDV)
         2. early buyers of each winner (first N buyers in the first minutes)
         3. candidates = wallets early in >= 2 winners
         4. ALL their buys in the train period are scored (+1 h / +6 h / +24 h after costs)
         5. smart wallets = enough buys, positive median, high hit rate
  TEST   6. signal = >= k smart wallets buy the same coin within the window in the test period
         7. enter `delay` seconds after the k-th buy; score +1 h / +6 h / +24 h after costs
         8. compare with baselines: every single smart-wallet buy, and random launches
"""
from __future__ import annotations

import random
import statistics
import time
from collections import defaultdict

import requests

from radar.evm import TRANSFER, EvmClient, pad, unpad
from radar.solana import receivers_excluding_distributors

INITIALIZE = "0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438"
SWAP = "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f"
MODIFY_LIQ = "0xf208f4912782fd25c7f114ca3723a2d5dd6f3bcc3ac8db5af63baa85f711d5ec"
GECKO = "https://api.geckoterminal.com/api/v2"


# ---------- decoding ----------
def word(data: str, i: int) -> str:
    return "0x" + data[2 + 64 * i: 2 + 64 * (i + 1)]


def sint(h: str, bits: int) -> int:
    v = int(h, 16) & ((1 << bits) - 1)
    return v - (1 << bits) if v >= 1 << (bits - 1) else v


def ratio(tick_a: int, tick_b: int, side: int) -> float:
    """Price multiple of the TOKEN from a to b. side 0 = token is currency0 (price = 1.0001^tick)."""
    d = tick_b - tick_a
    return 1.0001 ** (d if side == 0 else -d)


def net(mult: float, fee_pct: float, slip_pct: float) -> float:
    f, s = fee_pct / 100, slip_pct / 100
    return mult * (1 - f) ** 2 * (1 - s) / (1 + s) - 1


# ---------- chain reads ----------
def scan_pools(c: EvmClient, pm: str, quotes: set[str], start: int, end: int) -> dict[str, dict]:
    pools: dict[str, dict] = {}
    for lg in c.logs(start, end, [INITIALIZE], address=pm):
        c0, c1 = unpad(lg["topics"][2]), unpad(lg["topics"][3])
        tick = sint(word(lg["data"], 4), 24)
        b = int(lg["blockNumber"], 16)
        if c1 in quotes and c0 not in pools:
            pools[c0] = {"id": lg["topics"][1], "side": 0, "b": b, "tick0": tick}
        elif c0 in quotes and c1 not in pools:
            pools[c1] = {"id": lg["topics"][1], "side": 1, "b": b, "tick0": tick}
    return pools


def tick_at(c: EvmClient, pm: str, pool_id: str, block: int, look: int) -> int | None:
    """Tick of the first swap at/after `block` (within `look` blocks)."""
    logs = c.logs(block, block + look, [SWAP, pool_id], address=pm)
    if not logs:
        return None
    lg = min(logs, key=lambda l: (int(l["blockNumber"], 16), int(l.get("logIndex", "0x0"), 16)))
    return sint(word(lg["data"], 4), 24)


def tick_before(c: EvmClient, pm: str, pool_id: str, block: int, look: int) -> int | None:
    """Tick of the last swap at/before `block` (price 'now' if nobody traded since)."""
    logs = c.logs(max(1, block - look), block, [SWAP, pool_id], address=pm)
    if not logs:
        return None
    lg = max(logs, key=lambda l: (int(l["blockNumber"], 16), int(l.get("logIndex", "0x0"), 16)))
    return sint(word(lg["data"], 4), 24)


def early_buyers(c: EvmClient, pm: str, token: str, init_block: int, blocks: int, first_n: int) -> list[str]:
    logs = c.logs(init_block, init_block + blocks, [TRANSFER], address=token)
    logs.sort(key=lambda l: (int(l["blockNumber"], 16), int(l.get("logIndex", "0x0"), 16)))
    tr = [(unpad(l["topics"][1]), unpad(l["topics"][2])) for l in logs if len(l["topics"]) == 3]
    pmL = pm.lower()
    buyers = receivers_excluding_distributors([(f, t) for f, t in tr if f == pmL] + [(f, t) for f, t in tr if f != pmL])
    direct = {t for f, t in tr if f == pmL}
    return [w for w in buyers if w in direct][:first_n]


def wallet_buys(c: EvmClient, pm: str, wallets: list[str], start: int, end: int,
                max_buys: int = 10**9, routers: tuple[str, ...] = ()) -> tuple[list[tuple[str, str, int]], set[str]]:
    """All buys per wallet. A wallet is scanned on its own and dropped as a bot as soon as it
    passes max_buys (on Elysium some early buyers make tens of thousands of buys, which would
    otherwise take hours to download). Returns (buys, bots)."""
    out, bots = [], set()
    for w in wallets:
        mine: list[tuple[str, str, int]] = []
        s, step = start, c.max_range
        while s <= end:
            e = min(end, s + step - 1)
            try:
                # buys arrive from the PoolManager, or via app routers (Fomo swaps go through routers)
                logs = c.logs(s, e, [TRANSFER, [pad(pm)] + [pad(r) for r in routers], pad(w)])
            except RuntimeError:
                if step > 20000:
                    step //= 4
                    continue
                raise
            mine += [(w, lg["address"].lower(), int(lg["blockNumber"], 16)) for lg in logs]
            if len(mine) > max_buys:
                bots.add(w)
                break
            s = e + 1
        if w not in bots:
            out += mine
    return out, bots


def gecko_winners(network: str, min_fdv: float, pages: int = 10, pause: float = 2.2) -> dict[str, dict]:
    out: dict[str, dict] = {}

    def add(j):
        for p in j.get("data") or []:
            a = p["attributes"]
            base = (p["relationships"]["base_token"]["data"]["id"] or "").split("_", 1)[-1].lower()
            fdv = float(a.get("fdv_usd") or 0)
            if base and fdv >= min_fdv and fdv > out.get(base, {}).get("fdv", 0):
                out[base] = {"fdv": fdv, "name": a.get("name")}

    def get(path):
        for i in range(6):
            r = requests.get(GECKO + path, headers={"accept": "application/json"}, timeout=30)
            if r.status_code == 429:
                time.sleep(15)
                continue
            r.raise_for_status()
            return r.json()
        return {}

    for sort in ("h24_volume_usd_desc", "h24_tx_count_desc"):
        for p in range(1, pages + 1):
            add(get(f"/networks/{network}/pools?page={p}&sort={sort}"))
            time.sleep(pause)
    for d in (get(f"/networks/{network}/dexes?page=1").get("data") or []):
        for p in range(1, pages + 1):
            j = get(f"/networks/{network}/dexes/{d['id']}/pools?page={p}&sort=h24_volume_usd_desc")
            if not j.get("data"):
                break
            add(j)
            time.sleep(pause)
    return out


# ---------- scoring ----------
def rug_block(c, pm, pool, start: int, end: int) -> int | None:
    """First block where the pool's total liquidity falls to <= 10 % of its peak (liquidity pulled).
    Learned on Elysium (1 Dec): many launches are custom tokens whose contract removes all liquidity
    minutes after launch; after that the price stops updating but the coin is unsellable."""
    total, peak = 0, 0
    for lg in sorted(c.logs(pool["b"], end, [MODIFY_LIQ, pool["id"]], address=pm),
                     key=lambda l: (int(l["blockNumber"], 16), int(l.get("logIndex", "0x0"), 16))):
        total += sint(word(lg["data"], 2), 256)
        peak = max(peak, total)
        b = int(lg["blockNumber"], 16)
        if peak > 0 and total * 10 <= peak and b >= start:
            return b
    return None


def score_buy(c, pm, pool, block, horizons_blocks: dict[str, int], look: int, cost: tuple[float, float],
              delay_blocks: int = 0) -> dict | None:
    entry = block + delay_blocks
    rug = rug_block(c, pm, pool, entry - look, entry + max(horizons_blocks.values()))
    if rug is not None and rug <= entry:
        return None                       # already pulled: you could not have bought
    t0 = tick_at(c, pm, pool["id"], entry, look)
    if t0 is None:
        return None
    res = {}
    for name, hb in horizons_blocks.items():
        if rug is not None and rug <= entry + hb:
            res[name] = -1.0              # liquidity pulled before the horizon = total loss
            continue
        t1 = tick_before(c, pm, pool["id"], entry + hb, hb)
        if t1 is None:
            t1 = t0
        res[name] = net(ratio(t0, t1, pool["side"]), *cost)
    return res


def summarize(rows: list[dict], key: str) -> dict:
    xs = [r[key] for r in rows if r and key in r]
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "median": statistics.median(xs), "mean": statistics.mean(xs),
            "win": sum(x > 0 for x in xs) / len(xs), "2x": sum(x >= 1 for x in xs) / len(xs),
            "rug": sum(x <= -0.9 for x in xs) / len(xs)}


def pick_smart(stats: dict[str, list[dict]], min_buys: int, min_win: float, key: str = "24h") -> list[str]:
    out = []
    for w, rows in stats.items():
        s = summarize(rows, key)
        if s["n"] >= min_buys and s["median"] > 0 and s["win"] >= min_win:
            out.append(w)
    return out


def signals(buys: list[tuple[str, str, int]], smart: set[str], k: int, window_blocks: int) -> list[tuple[str, int, list[str]]]:
    """(token, block of k-th distinct smart buyer, buyers) – first time per token."""
    by_tok: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for w, tok, b in buys:
        if w in smart:
            by_tok[tok].append((b, w))
    out = []
    for tok, ev in by_tok.items():
        ev.sort()
        for i in range(len(ev)):
            ws, last = [], None
            for b, w in ev[i:]:
                if b - ev[i][0] > window_blocks:
                    break
                if w not in ws:
                    ws.append(w)
                    last = b
                if len(ws) >= k:
                    break
            if len(ws) >= k:
                out.append((tok, last, ws))
                break
    return out


# ---------- the full study ----------
def run(cfg: dict, rpc: str, log=print) -> dict:
    r = cfg["research"]
    c = EvmClient(rpc, int(r.get("max_log_range", 1_000_000)))
    pm = r["pool_manager"].lower()
    quotes = {q.lower() for q in r["quote_tokens"]}
    bph = int(3600 / float(r["seconds_per_block"]))                 # blocks per hour
    H = {"1h": bph, "6h": 6 * bph, "24h": 24 * bph}
    cost = (float(cfg["costs"]["fee_pct"]), float(cfg["costs"]["slippage_pct"]))
    head = c.head()
    split = c.block_at(int(r["test_start_ts"]))
    test_end = head - H["24h"]                                       # need 24 h of future for scoring
    log(f"head {head}, train < {split} <= test <= {test_end}")

    pools = scan_pools(c, pm, quotes, int(r.get("start_block", 1)), head)
    log(f"{len(pools)} pools")
    win = gecko_winners(r["geckoterminal"], float(r["winner_min_fdv"]))
    train_winners = [t for t in win if t in pools and pools[t]["b"] < split - H["24h"]]
    log(f"{len(win)} big coins on GeckoTerminal, {len(train_winners)} launched in train")

    hits: dict[str, set[str]] = defaultdict(set)
    eb = int(float(r["early_minutes"]) * 60 / float(r["seconds_per_block"]))
    for t in train_winners:
        for w in early_buyers(c, pm, t, pools[t]["b"], eb, int(r["early_first_n"])):
            hits[w].add(t)
    # No 'too often early' filter here: a real insider may be early in every winner.
    # Bots are removed below by buy count, and by precision (they also buy all the losers).
    cands = [w for w, s in hits.items() if len(s) >= 2]
    log(f"{len(cands)} candidates (early in >= 2 winners)")

    buys, bots = wallet_buys(c, pm, cands, int(r.get("start_block", 1)), test_end, int(r["max_buys_per_wallet"]),
                             tuple(x.lower() for x in r.get("routers", [])))
    buys = [x for x in buys if x[1] in pools]
    log(f"{len(buys)} candidate buys ({len(bots)} bot wallets dropped)")

    look = H["1h"]
    train_stats: dict[str, list[dict]] = defaultdict(list)
    seen = set()
    for w, tok, b in buys:
        if b >= split or (w, tok) in seen:
            continue
        seen.add((w, tok))                                           # first buy per wallet+coin
        s = score_buy(c, pm, pools[tok], b, H, look, cost)
        if s:
            train_stats[w].append(s)
    smart = set(pick_smart(train_stats, int(r["min_train_buys"]), float(r["min_train_win"])))
    log(f"{len(smart)} smart wallets")

    test_buys = [x for x in buys if split <= x[2] <= test_end]
    delay = int(float(r["entry_delay_s"]) / float(r["seconds_per_block"]))
    wb = int(float(r["signal_window_min"]) * 60 / float(r["seconds_per_block"]))
    result = {"pools": len(pools), "train_winners": len(train_winners), "candidates": len(cands),
              "smart": sorted(smart), "by_k": {}}
    for k in r["k_values"]:
        sig = signals(test_buys, smart, int(k), wb)
        rows = [score_buy(c, pm, pools[t], b, H, look, cost, delay) for t, b, _ in sig]
        result["by_k"][str(k)] = {h: summarize(rows, h) for h in H} | {"signals": len(sig)}
        log(f"k={k}: {len(sig)} signals, 24h {result['by_k'][str(k)]['24h']}")

    rnd = random.Random(7)
    test_launches = [t for t, p in pools.items() if split <= p["b"] <= test_end]
    sample = rnd.sample(test_launches, min(int(r["baseline_sample"]), len(test_launches)))
    base_rows = [score_buy(c, pm, pools[t], pools[t]["b"] + delay + eb // 2, H, look, cost) for t in sample]
    result["baseline_random_launch"] = {h: summarize(base_rows, h) for h in H}
    log(f"baseline random launches 24h {result['baseline_random_launch']['24h']}")
    return result
