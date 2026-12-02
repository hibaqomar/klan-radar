"""sol_raw parsing on realistic jsonParsed shapes + collector analysis on a synthetic universe."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar import collector, sol_raw

W, POOL, MINT, SOL = "Wallet1", "PoolVault", "MemeMint", sol_raw.SOL_MINT


def tx(t, pre, post, keys=(), preb=(), postb=(), err=None):
    bal = lambda xs: [{"owner": o, "mint": m, "uiTokenAmount": {"uiAmount": a}} for o, m, a in xs]
    return {"blockTime": t, "transaction": {"message": {"accountKeys": [{"pubkey": k} for k in keys]}},
            "meta": {"err": err, "preTokenBalances": bal(pre), "postTokenBalances": bal(post),
                     "preBalances": list(preb), "postBalances": list(postb)}}


def test_wallet_buy_paid_in_sol():
    t = tx(1, [(POOL, MINT, 1000)], [(POOL, MINT, 900), (W, MINT, 100)], keys=[W, POOL],
           preb=[5_000_000_000, 0], postb=[4_000_000_000, 0])
    assert sol_raw.wallet_buys(t, W, {SOL}) == [MINT]


def test_airdrop_and_sell_and_failed_are_not_buys():
    airdrop = tx(1, [], [(W, MINT, 100)], keys=[W], preb=[5e9], postb=[5e9])
    sell = tx(2, [(W, MINT, 100)], [(W, MINT, 0), (W, SOL, 1)], keys=[W], preb=[5e9], postb=[6e9])
    failed = tx(3, [(POOL, MINT, 1000)], [(POOL, MINT, 900), (W, MINT, 100)], keys=[W], preb=[5e9], postb=[4e9],
                err={"x": 1})
    assert sol_raw.wallet_buys(airdrop, W, {SOL}) == []
    assert sol_raw.wallet_buys(sell, W, {SOL}) == []
    assert sol_raw.wallet_buys(failed, W, {SOL}) == []


def test_early_buyers_order_and_pool_excluded():
    txs = [tx(10, [(POOL, MINT, 1000)], [(POOL, MINT, 990), ("A", MINT, 10)]),
           tx(11, [(POOL, MINT, 990)], [(POOL, MINT, 980), ("B", MINT, 10)]),
           tx(12, [(POOL, MINT, 980)], [(POOL, MINT, 970), ("C", MINT, 10)]),
           tx(9, [], [(POOL, MINT, 1000)])]                     # creation: pool gets supply
    assert sol_raw.early_buyers_from_txs(txs, MINT, 50) == ["A", "B", "C"]


def path(kind):
    if kind == "win":   # 6x within 3 h, ends 3x
        return [[t, 1 + 5 * min(t / 10800, 1) if t <= 10800 else 3.0] for t in range(0, 86401, 900)]
    return [[t, max(0.1, 1 - t / 20000)] for t in range(0, 86401, 900)]


def test_analyze_finds_insiders_and_compares_with_baseline():
    u = {"pools": {}}
    for n in range(200):
        win = n % 5 == 0
        early = [["bot", 1000 * n + 5], [f"rnd{n % 7}", 1000 * n + 30]]
        if win:
            early += [[w, 1000 * n + 20 + i] for i, w in enumerate(("ins1", "ins2", "ins3"))]
        u["pools"][f"M{n}"] = {"pool": "P", "created": 1000 * n, "early": early, "path": path("win" if win else "lose")}
    cfg = {"costs": {"fee_pct": 0.5, "slippage_pct": 2.0},
           "collect": {"min_coins": 100, "train_share": 0.6, "winner_peak_x": 5, "min_wallet_coins": 4, "lift": 3,
                       "k_values": [1, 3], "entry_delay_s": 60}}
    res = collector.analyze(u, cfg)
    assert res["ready"] and set(res["smart"]) == {"ins1", "ins2", "ins3"}
    assert res["by_k"]["3"]["signals"] == 16 and res["by_k"]["3"]["hit_peak"] == 1.0
    assert res["baseline_test"]["hit_peak"] < 0.3


def test_analyze_waits_for_data():
    assert collector.analyze({"pools": {}}, {"costs": {"fee_pct": 0, "slippage_pct": 0},
                                             "collect": {"min_coins": 10}})["ready"] is False


def test_collect_registers_buyers_and_paths(monkeypatch):
    NOW = 2_000_000_000

    class G:
        def get(self, path, params=None):
            if params.get("page", 1) > 1:
                return {}
            data = []
            for i, age in enumerate((3600, 30 * 3600)):          # one young, one old coin
                data.append({"attributes": {"address": f"P{i}", "fdv_usd": 1e5,
                                            "pool_created_at": __import__("time").strftime(
                                                "%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime(NOW - age)),
                                            "name": f"C{i}"},
                             "relationships": {"base_token": {"data": {"id": f"solana_M{i}"}}}})
            return {"data": data}

    class H:
        credits = 0

        def history(self, address, oldest_first, limit, gte=None, lte=None):
            return [tx(NOW - 3500, [(POOL, address, 1000)], [(POOL, address, 990), ("A", address, 10)])]

    monkeypatch.setattr(collector, "candles", lambda g, pool, until: [(until - 25 * 3600 + i * 900, 1.0, 1.0 + i / 10)
                                                                       for i in range(100)])
    cfg = {"quote_mints": [], "collect": {"new_pool_pages": 2, "early_max_age_h": 12, "early_txs": 200,
                                          "early_first_n": 50, "max_early_per_run": 10, "max_labels_per_run": 10}}
    u = collector.collect({"pools": {}}, G(), H(), cfg, now=NOW, log=lambda m: None)
    p0, p1 = u["pools"]["M0"], u["pools"]["M1"]
    assert p0["early"] == [["A", NOW - 3500]] and "path" not in p0          # young: buyers, no path yet
    assert p1["early"] is None and "path" not in p1                         # old without buyers: not worth a path
    u["pools"]["M1"]["early"] = [["A", NOW - 30 * 3600]]                    # old coin WITH buyers gets a path
    u = collector.collect(u, G(), H(), cfg, now=NOW, log=lambda m: None)
    assert len(u["pools"]["M1"]["path"]) > 20
