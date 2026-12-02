from radar import copytrade_sol as ct

W = "Wallet111"
M = "Mint1pump"


def tx(ts, owner_sol, tok_changes, programs=(ct.PUMP,), err=None):
    """owner_sol: {owner: sol change}; tok_changes: [(owner, mint, pre, post)]"""
    owners = list(owner_sol)
    return {
        "blockTime": ts,
        "meta": {"err": err,
                 "preBalances": [10_000_000_000 for _ in owners],
                 "postBalances": [int(10_000_000_000 + owner_sol[o] * 1e9) for o in owners],
                 "preTokenBalances": [{"owner": o, "mint": m, "uiTokenAmount": {"uiAmount": a}} for o, m, a, _ in tok_changes],
                 "postTokenBalances": [{"owner": o, "mint": m, "uiTokenAmount": {"uiAmount": b}} for o, m, _, b in tok_changes]},
        "transaction": {"message": {"accountKeys": [{"pubkey": o} for o in owners],
                                    "instructions": [{"programId": p} for p in programs]}},
    }


def test_buy_sell_and_price():
    b = tx(100, {W: -1.0, "Curve": 1.0}, [(W, M, 0, 1000), ("Curve", M, 5000, 4000)])
    s = tx(4000, {W: 3.0, "Curve": -3.0}, [(W, M, 1000, 0), ("Curve", M, 4000, 5000)])
    assert ct.wallet_trades(b, W) == [(100, M, "buy", 1000, 1.0)]
    assert ct.wallet_trades(s, W) == [(4000, M, "sell", 1000, 3.0)]
    assert abs(ct.swap_price(b, M) - 0.001) < 1e-9
    rt = ct.round_trips(ct.wallet_trades(b, W) + ct.wallet_trades(s, W))
    assert rt == [{"mint": M, "buy": 100, "sell": 4000, "sol_in": 1.0, "sol_out": 3.0}]


def test_failed_and_airdrop_ignored():
    assert ct.wallet_trades(tx(1, {W: -1.0}, [(W, M, 0, 5)], err="x"), W) == []
    assert ct.wallet_trades(tx(1, {W: 0.0}, [(W, M, 0, 5)]), W) == []


def test_graduated_mints_needs_pump_program():
    g = tx(50, {"A": 0.0}, [("A", M, 10, 0), ("A", ct.WSOL, 0, 5)])
    assert ct.graduated_mints([g]) == {M: 50}
    assert ct.graduated_mints([tx(50, {"A": 0.0}, [("A", M, 10, 0)], programs=("Other",))]) == {}


def test_net_and_summary():
    assert abs(ct.net(1.0, 2.0, 0.0, 0.0) - 1.0) < 1e-12
    assert ct.net(1.0, 1.0, 0.5, 2.0) < 0
    s = ct.summarize([-1.0, 0.5, 1.5])
    assert s["n"] == 3 and s["2x"] == 1 / 3 and s["minus50"] == 1 / 3


def test_is_bot():
    many = [tx(i * 60, {W: 0.0}, []) for i in range(200)]
    assert ct.is_bot(many, 200, 150)
    assert not ct.is_bot(many[:100], 200, 150)


def test_big_buyers():
    a = tx(1, {"Big": -2.0, "Small": -0.1, "Curve": 2.1}, [("Big", M, 0, 10), ("Small", M, 0, 1), ("Curve", M, 100, 89)])
    assert ct.big_buyers([a], M, 1.0) == {"Big"}
