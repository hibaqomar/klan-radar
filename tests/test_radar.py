import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.solana import extract_buys, receivers_excluding_distributors
from radar.detector import Buy, detect
from radar.measure import due_horizons, net_return, scorecard, verdict
from radar.prices import pick_best

W = "WALLET_A"
SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
Q = {SOL, USDC}
SIG = {"window_minutes": 60, "min_wallets_same_clan": 3, "min_clans": 2,
       "min_total_wallets": 3, "cooldown_hours": 24, "min_liquidity_usd": 0}


# ---------- extract_buys ----------
def test_buy_paid_with_sol():
    tx = {"type": "SWAP", "tokenTransfers": [{"toUserAccount": W, "mint": "MEME", "tokenAmount": 100}],
          "nativeTransfers": [{"fromUserAccount": W, "amount": 10**9}]}
    assert extract_buys(tx, W, Q) == ["MEME"]


def test_buy_paid_with_usdc_gasless_untagged():
    tx = {"type": "UNKNOWN", "feePayer": "FOMO_RELAYER",
          "tokenTransfers": [{"fromUserAccount": W, "mint": USDC, "tokenAmount": 50},
                             {"toUserAccount": W, "mint": "MEME", "tokenAmount": 9}]}
    assert extract_buys(tx, W, Q) == ["MEME"]


def test_sell_is_not_a_buy():
    tx = {"type": "SWAP", "tokenTransfers": [{"fromUserAccount": W, "mint": "MEME", "tokenAmount": 9},
                                             {"toUserAccount": W, "mint": SOL, "tokenAmount": 1}]}
    assert extract_buys(tx, W, Q) == []


def test_airdrop_spam_ignored():
    tx = {"type": "TRANSFER", "tokenTransfers": [{"toUserAccount": W, "mint": "SPAM", "tokenAmount": 1e6}]}
    assert extract_buys(tx, W, Q) == []


def test_failed_tx_ignored():
    tx = {"type": "SWAP", "transactionError": {"x": 1},
          "tokenTransfers": [{"toUserAccount": W, "mint": "MEME", "tokenAmount": 1}]}
    assert extract_buys(tx, W, Q) == []


# ---------- detect ----------
def b(w, clan, mint="MEME", ts=1000):
    return Buy(w, clan, mint, ts, f"sig-{w}-{mint}-{ts}")


def test_three_in_same_clan_triggers():
    s = detect([b("a", "c1"), b("b", "c1", ts=1500), b("c", "c1", ts=2000)], 2100, SIG, {})
    assert len(s) == 1 and s[0].kind == "clan" and s[0].clans == {"c1": 3}
    assert s[0].first_buy_ts == 1000 and s[0].last_buy_ts == 2000


def test_two_in_clan_not_enough():
    assert detect([b("a", "c1"), b("b", "c1")], 1100, SIG, {}) == []


def test_same_wallet_twice_counts_once():
    assert detect([b("a", "c1"), b("a", "c1", ts=1100), b("b", "c1")], 1200, SIG, {}) == []


def test_multi_clan_triggers():
    s = detect([b("a", "c1"), b("b", "c1"), b("x", "c2")], 1200, SIG, {})
    assert len(s) == 1 and s[0].kind == "multi-clan" and s[0].total_wallets == 3


def test_outside_window_ignored():
    buys = [b("a", "c1", ts=0), b("b", "c1", ts=3000), b("c", "c1", ts=5000)]
    assert detect(buys, 5000, SIG, {}) == []   # window 3600 s: first buy too old


def test_cooldown_and_ignore():
    buys = [b("a", "c1"), b("b", "c1"), b("c", "c1")]
    assert detect(buys, 1100, SIG, {"MEME": 1000}) == []
    assert detect(buys, 1100, SIG, {}, ignore={"MEME"}) == []


# ---------- measure ----------
def test_net_return_flat_price_loses_costs():
    r = net_return(1.0, 1.0, fee_pct=0.5, slip_pct=2.0)
    assert r == pytest.approx((0.995 ** 2) * 0.98 / 1.02 - 1)
    assert -0.06 < r < -0.04


def test_net_return_double_and_rug():
    assert net_return(1.0, 2.0, 0, 0) == pytest.approx(1.0)
    assert net_return(1.0, 0.0, 0.5, 2) == pytest.approx(-1.0)


def test_due_horizons():
    a = {"detected_ts": 0, "results": {"1": {}}}
    assert due_horizons(a, 3600 * 25, [1, 24, 168]) == [24]


def test_scorecard_and_verdict():
    alerts = [{"results": {"24": {"net": r}}} for r in (-0.5, -0.4, -1.0, 3.0)]
    card = scorecard(alerts, 24)
    assert card["n"] == 4 and card["rugs"] == 1 and card["win_rate"] == 0.25
    assert "For tidlig" in verdict(card, 30)
    assert "få store vinnere" in verdict(card, 4)
    assert scorecard([], 24) is None


# ---------- prices ----------
def test_pick_most_liquid_pair():
    pairs = [
        {"baseToken": {"address": "M", "symbol": "M"}, "priceUsd": "0.1", "liquidity": {"usd": 1000}},
        {"baseToken": {"address": "M", "symbol": "M"}, "priceUsd": "0.2", "liquidity": {"usd": 50000}},
        {"baseToken": {"address": "OTHER"}, "priceUsd": "9", "liquidity": {"usd": 9e9}},
    ]
    best = pick_best(pairs, {"M"})
    assert best["M"]["price_usd"] == 0.2 and "OTHER" not in best
