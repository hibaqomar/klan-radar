"""Trend-following test on liquid coins (data/majors.json.gz), daily closes.

No look-ahead: the signal uses closes up to day t; the position is held from the close of day t+1
(one full day of delay). Costs are charged on every change in weight.
Rules are fixed in advance (standard literature lookbacks) and every neighbour is reported, not
just the best. Two periods are shown separately: 2019-2022 and 2023-now.
Portfolio: equal weight across the coins whose signal is on (each at most 1/N), rest in cash.
"""
import gzip
import json
import math
import statistics as st
import sys
from datetime import datetime, timezone

COST = 0.002          # per side (taker fee + slippage on liquid majors)


def load(path):
    return json.loads(gzip.decompress(open(path, "rb").read()))


def closes_by_day(data):
    """{coin: {day_index: close}} with day_index = unix_day."""
    return {c: {row[0] // 86400: row[4] for row in rows} for c, rows in data.items()}


# ---- signals: return True/False for 'long' using closes up to and including day d
def sig_tsmom(px, d, look):
    a, b = px.get(d), px.get(d - look)
    return a is not None and b is not None and a > b


def sig_ma(px, d, look):
    xs = [px.get(d - k) for k in range(look)]
    if any(x is None for x in xs):
        return False
    return px[d] > sum(xs) / look


def make_breakout(enter, exit_):
    state = {}

    def sig(px, d, coin):
        win_hi = [px.get(d - k) for k in range(1, enter + 1)]
        win_lo = [px.get(d - k) for k in range(1, exit_ + 1)]
        if any(x is None for x in win_hi + win_lo) or px.get(d) is None:
            return False
        on = state.get(coin, False)
        if not on and px[d] > max(win_hi):
            on = True
        elif on and px[d] < min(win_lo):
            on = False
        state[coin] = on
        return on
    return sig


def backtest(cl, rule, days, coins):
    """rule(coin, px, d) -> bool. Returns list of (day, daily portfolio return) and avg exposure."""
    w_prev = {c: 0.0 for c in coins}
    rets, expo = [], []
    signal = {}
    for d in days:
        # position for day d was decided at close of d-2 (signal) -> set at close d-1 -> earns d-1 -> d
        live = [c for c in coins if cl[c].get(d - 2) is not None]          # coins that existed then
        n = max(len(live), 1)
        w = {c: (1.0 / n if signal.get((c, d - 2)) else 0.0) for c in coins}
        r = 0.0
        for c in coins:
            p0, p1 = cl[c].get(d - 1), cl[c].get(d)
            if w[c] and p0 and p1:
                r += w[c] * (p1 / p0 - 1)
        turnover = sum(abs(w[c] - w_prev[c]) for c in coins)
        r -= turnover * COST
        rets.append((d, r))
        expo.append(sum(w.values()))
        w_prev = w
        for c in coins:
            signal[(c, d)] = rule(c, cl[c], d)
    return rets, st.fmean(expo) if expo else 0


def buy_hold(cl, days, coins):
    """Equal weight across coins that have a price, rebalanced daily (no costs: generous to it)."""
    out = []
    for d in days:
        rs = [cl[c][d] / cl[c][d - 1] - 1 for c in coins if cl[c].get(d) and cl[c].get(d - 1)]
        out.append((d, st.fmean(rs) if rs else 0.0))
    return out


def metrics(rets):
    if not rets:
        return {}
    eq, peak, mdd = 1.0, 1.0, 0.0
    for _, r in rets:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    yrs = len(rets) / 365
    rs = [r for _, r in rets]
    sd = st.pstdev(rs) * math.sqrt(365)
    cagr = eq ** (1 / yrs) - 1 if yrs > 0 and eq > 0 else -1
    return {"CAGR": cagr, "vol": sd, "Sharpe": (st.fmean(rs) * 365) / sd if sd else 0, "maxDD": mdd, "x": eq}


def fmt(m, expo=None):
    if not m:
        return "n/a"
    s = f"CAGR {m['CAGR']:+7.1%}  vol {m['vol']:5.0%}  Sharpe {m['Sharpe']:5.2f}  maxDD {m['maxDD']:+6.0%}  x{m['x']:.2f}"
    return s + (f"  invested {expo:4.0%}" if expo is not None else "")


def day(y, mo=1, d=1):
    return int(datetime(y, mo, d, tzinfo=timezone.utc).timestamp()) // 86400


def main(path="data/majors.json.gz"):
    data = load(path)
    cl = closes_by_day(data)
    last = min(max(v) for v in cl.values())
    periods = {"2019-2022": (day(2019), day(2023)), "2023-now": (day(2023), last + 1), "ALL 2019-now": (day(2019), last + 1)}
    btc = {"BTC": cl["BTC"]}
    rules = {}
    for L in (20, 60, 120):
        rules[f"TSMOM {L}d"] = (lambda L: lambda c, px, d: sig_tsmom(px, d, L))(L)
    for L in (50, 100, 200):
        rules[f"price > MA{L}"] = (lambda L: lambda c, px, d: sig_ma(px, d, L))(L)
    for e, x in ((20, 10), (50, 20)):
        rules[f"breakout {e}/{x}"] = (lambda e, x: (lambda f: lambda c, px, d: f(px, d, c))(make_breakout(e, x)))(e, x)
    coins = sorted(cl)
    print(f"coins: {', '.join(coins)}  | costs {COST:.1%} per side, 1-day delay, equal weight (max 1/N each)")
    print("NB: universe = coins that exist on Coinbase today (survivorship) – benchmarks use the same coins.\n")
    for pname, (a, b) in periods.items():
        days = list(range(a, b))
        print(f"=== {pname} ===")
        print(f"  {'Buy & hold BTC':22s} {fmt(metrics(buy_hold(btc, days, ['BTC'])))}")
        print(f"  {'Buy & hold all (EW)':22s} {fmt(metrics(buy_hold(cl, days, coins)))}")
        for name, rule in rules.items():
            if name.startswith("breakout"):                         # stateful: rebuild per period
                e, x = map(int, name.split()[1].split("/"))
                rule = (lambda f: lambda c, px, d: f(px, d, c))(make_breakout(e, x))
            r, expo = backtest(cl, rule, days, coins)
            print(f"  {name:22s} {fmt(metrics(r), expo)}")
            if name == "TSMOM 60d":
                rb, eb = backtest(btc, rule, days, ["BTC"])
                print(f"  {'  (BTC only)':22s} {fmt(metrics(rb), eb)}")
        print()
    print("=== Robustness: single assets, every rule, ALL 2019-now (and 2023-now) ===")
    for coin in ("BTC", "ETH", "SOL"):
        one = {coin: cl[coin]}
        a, b = periods["ALL 2019-now"]
        bh = metrics(buy_hold(one, list(range(a, b)), [coin]))
        bh2 = metrics(buy_hold(one, list(range(*periods["2023-now"])), [coin]))
        print(f"  {coin} buy & hold        Sharpe {bh['Sharpe']:.2f} CAGR {bh['CAGR']:+.0%} maxDD {bh['maxDD']:+.0%} | 2023-now Sharpe {bh2['Sharpe']:.2f} maxDD {bh2['maxDD']:+.0%}")
        for name, rule in rules.items():
            if name.startswith("breakout"):
                e, x = map(int, name.split()[1].split("/"))
                rule = (lambda f: lambda c, px, d: f(px, d, c))(make_breakout(e, x))
            r, ex = backtest(one, rule, list(range(a, b)), [coin])
            m = metrics(r)
            if name.startswith("breakout"):
                e, x = map(int, name.split()[1].split("/"))
                rule = (lambda f: lambda c, px, d: f(px, d, c))(make_breakout(e, x))
            m2 = metrics(backtest(one, rule, list(range(*periods["2023-now"])), [coin])[0])
            print(f"    {name:18s} Sharpe {m['Sharpe']:.2f} CAGR {m['CAGR']:+.0%} maxDD {m['maxDD']:+.0%} invested {ex:.0%} | "
                  f"2023-now Sharpe {m2['Sharpe']:.2f} maxDD {m2['maxDD']:+.0%}")


if __name__ == "__main__":
    main(*sys.argv[1:])
