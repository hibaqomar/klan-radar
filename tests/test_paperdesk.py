from radar.paperdesk import Desk, fomo_fee


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def q(p, liq=50000, h1=50):
    return {"price": p, "liq": liq, "h1": h1, "sym": "TST"}


def make():
    msgs, clock = [], Clock()
    d = Desk(send=msgs.append, now=clock)
    return d, msgs, clock


def step(d, clock, m, price, secs=15, **kw):
    clock.t += secs
    d.on_prices({m: q(price, **kw)})


def test_dip_buy_take_profit_and_trail():
    d, msgs, clock = make()
    d.on_migration("M", ts=clock.t)
    for _ in range(40):                       # 10 min at price 1.0 -> passes at age 600 s
        step(d, clock, "M", 1.0)
    assert d.watch["M"]["passed"]
    step(d, clock, "M", 0.84)                 # -16 % from 10-min high -> paper buy
    assert "M" in d.pos and "Bought" in msgs[-1]
    cost = d.pos["M"]["cost"]
    assert abs(cost - 36.42 * 0.12) < 0.01
    step(d, clock, "M", 1.75)                 # >= 2x entry (entry ~0.848) -> sell 50 %
    assert d.pos["M"]["tp"] and "Took profit" in msgs[-1]
    step(d, clock, "M", 3.0)
    step(d, clock, "M", 1.7)                  # 40 % below 3.0 peak -> sell rest
    assert "M" not in d.pos and d.closed[-1]["why"] == "trail 40%" and d.closed[-1]["pnl"] > 0


def test_stop_crash_and_filters():
    d, msgs, clock = make()
    for m in ("A", "B", "C"):
        d.on_migration(m, ts=clock.t)
    for _ in range(40):
        clock.t += 15
        d.on_prices({"A": q(1.0), "B": q(1.0, liq=3000), "C": q(1.0)})
    assert "B" not in d.watch and d.stats["skip"]["liquidity < $10,000"] == 1
    clock.t += 15
    d.on_prices({"A": q(0.83), "C": q(0.5)})  # A dips -> buy; C -50 % -> crash skip
    assert "A" in d.pos and "C" not in d.watch and d.stats["skip"]["crash"] == 1
    step(d, clock, "A", 0.6)                  # below -25 % stop
    assert "A" not in d.pos and d.closed[-1]["why"] == "stop" and d.closed[-1]["pnl"] < 0


def test_no_dip_and_fees():
    d, msgs, clock = make()
    d.on_migration("N", ts=clock.t)
    for _ in range(40 + 125):                 # pass, then 31 min without a dip
        step(d, clock, "N", 1.0)
    assert d.stats["skip"].get("no dip") == 1
    assert fomo_fee(3) == 0.10 and abs(fomo_fee(10) - 0.2) < 1e-9 and fomo_fee(100) == 0.95


def test_gate_blocks_when_cold_and_allows_when_hot():
    msgs, clock = [], Clock()
    d = Desk(send=msgs.append, now=clock, gated=True)
    d.heat = {"state": "COLD", "value": -0.05, "ts": 0}
    d.on_migration("G", ts=clock.t)
    for _ in range(40):
        step(d, clock, "G", 1.0)
    step(d, clock, "G", 0.84)
    assert "G" not in d.pos and d.stats["skip"]["market cold"] == 1
    d.heat = {"state": "HOT", "value": 0.03, "ts": 0}
    d.on_migration("H", ts=clock.t)
    for _ in range(40):
        step(d, clock, "H", 1.0)
    step(d, clock, "H", 0.84)
    assert "H" in d.pos and d.pos["H"]["feat"]["heat"] == "HOT"


def test_pump_pulse_counts_and_2x_share():
    from radar.paperdesk import PumpPulse
    clock = Clock()
    clock.t = 86400 * 100 + 10
    p = PumpPulse(now=clock)
    for m in ("a", "b"):
        p.on_migration(m)
    clock.t += 700
    p.on_prices({"a": q(1.0), "b": q(1.0)})          # p0 set at age >= 10 min
    clock.t += 3600
    p.on_prices({"a": q(2.5), "b": q(1.1)})
    clock.t += 6 * 3600
    p.on_prices({"a": q(1.0), "b": q(1.0)})          # finalize
    assert p.days[str(100)] == [2, 2, 1] and not p.track


def test_shadow_fixed_size_keeps_trading_when_bank_low():
    msgs, clock = [], Clock()
    d = Desk(send=msgs.append, now=clock, fixed_size=4.37)
    d.bank = 5.0
    d.on_migration("S", ts=clock.t)
    for _ in range(40):
        step(d, clock, "S", 1.0)
    step(d, clock, "S", 0.84)
    assert "S" in d.pos and abs(d.pos["S"]["cost"] - 4.37) < 1e-9 and d.stats["reasons"]["S"] == "bought"


def test_health_watchdog_flags_silent_desk():
    from radar.paperdesk import Desk
    clock = [1000.0]
    d = Desk(send=lambda *_: None, now=lambda: clock[0], label="SHADOW", fixed_size=4.37)
    assert d.health() is None
    for i in range(40):
        d.on_migration(f"m{i}")
    clock[0] += 7 * 3600
    w = d.health()
    assert w and "SHADOW" in w and "40" in w
    assert d.health() is None          # not repeated within 6 h
