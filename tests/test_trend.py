import analyze_trend as T


def series(prices, start=1000):
    return {start + i: p for i, p in enumerate(prices)}


def test_no_lookahead_jump_not_captured():
    # flat at 100 for 200 days, then +1 % on day 200 (signal turns on at close of day 200),
    # then a +50 % jump on day 201. With 1-day delay we can only be in from close of day 201,
    # so the +50 % jump must NOT be earned.
    p = [100.0] * 200 + [101.0, 151.5, 151.5, 151.5]
    cl = {"X": series(p)}
    rule = lambda c, px, d: T.sig_tsmom(px, d, 20)
    days = list(range(1000 + 150, 1000 + len(p)))
    rets, _ = T.backtest(cl, rule, days, ["X"])
    total = 1.0
    for _, r in rets:
        total *= 1 + r
    assert total < 1.0001          # only costs, no jump


def test_trend_is_earned_after_delay():
    p = [100.0] * 150 + [100.0 * 1.01 ** k for k in range(1, 60)]
    cl = {"X": series(p)}
    rule = lambda c, px, d: T.sig_ma(px, d, 50)
    rets, expo = T.backtest(cl, rule, list(range(1100, 1000 + len(p))), ["X"])
    m = T.metrics(rets)
    assert m["x"] > 1.4 and expo > 0.5


def test_costs_charged_on_turnover():
    import random
    rnd = random.Random(1)
    p = [100.0]
    for _ in range(400):
        p.append(p[-1] * (1 + rnd.gauss(0, 0.02)))
    cl = {"X": series(p)}
    rule = lambda c, px, d: T.sig_tsmom(px, d, 1)
    days = list(range(1005, 1000 + len(p)))
    old = T.COST
    try:
        T.COST = 0.0
        free = T.metrics(T.backtest(cl, rule, days, ["X"])[0])["x"]
        T.COST = 0.002
        paid = T.metrics(T.backtest(cl, rule, days, ["X"])[0])["x"]
    finally:
        T.COST = old
    assert paid < free * 0.9           # ~200 switches x 0.2 % must show up


def test_breakout_state():
    f = T.make_breakout(5, 3)
    px = series([10, 10, 10, 10, 10, 12, 12, 11, 9, 9])
    on = [f(px, d, "X") for d in range(1005, 1010)]
    assert on[0] is True and on[-1] is False
