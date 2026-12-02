"""Simulated Solana study: insiders early in winners, dumb money + a bot. Gecko & Helius are faked."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar import research_sol as RS

NOW = int(time.time())
SPLIT = NOW - 10 * 86400
INS = ["INS1", "INS2", "INS3"]
DUMB = ["D1", "D2", "D3", "D4"]


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def build():
    coins = {}
    for n in range(40):
        created = SPLIT - 20 * 86400 + n * 18 * 3600        # spread over ~30 days (train + test)
        good = n % 4 == 0
        coins[f"M{n}"] = {"created": created, "good": good}
    return coins


COINS = build()


class FakeGecko:
    def get(self, path, params=None):
        params = params or {}
        if path.endswith("/pools") and "tokens" not in path or "trending" in path or "new_pools" in path:
            if params.get("page", 1) > 1 or "trending" in path or "new_pools" in path:
                return {}
            data = [{"attributes": {"address": f"P{m}", "fdv_usd": 5e6 if c["good"] else 5e4,
                                    "pool_created_at": iso(c["created"])},
                     "relationships": {"base_token": {"data": {"id": f"solana_{m}"}}}} for m, c in COINS.items()]
            return {"data": data}
        return {}


def fake_candles(g, pool, until):
    m = pool[1:]
    c = COINS[m]
    rows = []
    for t in range(c["created"], min(until, c["created"] + 4 * 86400), RS.CANDLE):
        age = (t - c["created"]) / 3600
        p = (1 + 2 * min(age / 3, 1)) if c["good"] else max(0.2, 1 - 0.8 * min(age / 6, 1))
        rows.append((t, p, p))
    return [r for r in rows if r[0] < until][-1000:]


def fake_early(key, mint, want_txs, max_pages):
    c = COINS[mint]
    return ["BOT"] + DUMB[:2] + (INS if c["good"] else [])


class FakeHelius:
    """Returns synthetic 'full' transactions in which the early buyers' balance of the mint goes up."""
    gtfa_ok, credits = True, 0

    def history(self, address, oldest_first, limit, gte=None, lte=None):
        buyers = fake_early(None, address, 0, 0)
        return [{"blockTime": COINS[address]["created"] + i, "meta": {
            "preTokenBalances": [], "postTokenBalances": [
                {"owner": w, "mint": address, "uiTokenAmount": {"uiAmount": 10}}]}} for i, w in enumerate(buyers)]


def fake_swaps(h, w, since, until, quote, max_buys):
    out = []
    for m, c in COINS.items():
        ts = c["created"] + 120
        if not (since <= ts <= until):
            continue
        if w in INS and c["good"]:
            out.append((w, m, ts + INS.index(w) * 60))
        elif w in DUMB and int(m[1:]) % 5 == DUMB.index(w):   # mostly losers
            out.append((w, m, ts))
        elif w == "BOT":
            out.append((w, m, ts))
    return out, w == "BOT" and len(out) > max_buys


def test_solana_study_end_to_end(monkeypatch):
    monkeypatch.setattr(RS, "candles", fake_candles)
    monkeypatch.setattr(RS, "wallet_swaps", fake_swaps)
    cfg = {"costs": {"fee_pct": 0.5, "slippage_pct": 2.0}, "quote_mints": [],
           "research_solana": {"test_start_ts": SPLIT, "train_days": 21, "test_days": 10, "winner_min_fdv": 1e6, "gecko_pages": 1,
                               "early_txs": 400, "early_first_n": 50, "max_sig_pages": 5, "max_buys_per_wallet": 20,
                               "score_buys_per_wallet": 60, "min_train_buys": 3, "min_train_win": 0.4,
                               "k_values": [1, 3], "signal_window_min": 60, "entry_delay_s": 60,
                               "baseline_sample": 10}}
    res = RS.run(cfg, "key", log=lambda m: None, gecko=FakeGecko(), helius=FakeHelius())
    assert set(res["smart"]) == set(INS) and res["bots"] == 1
    k3 = res["by_k"]["3"]
    assert k3["signals"] >= 2 and k3["24h"]["median"] > 1.0
    assert res["baseline_random_launch"]["24h"]["n"] > 0


def test_price_helpers():
    cs = [(0, 1.0, 1.0), (900, 1.0, 2.0), (1800, 2.0, 3.0)]
    assert RS.price_after(cs, 100) == 1.0      # next candle open
    assert RS.price_at(cs, 1800) == 2.0        # last finished candle close
    assert RS.price_at(cs, 10**6) == 3.0       # no more trades: unchanged
    assert RS.score(cs, 0, {"x": 2700}, (0, 0))["x"] == pytest.approx(2.0)
