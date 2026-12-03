"""'Sudden buying surge' backtest on established small caps (offline, data/surge-candles.json).

Signal at the close of hour i:  volume_i / median(volume over prior 72 candles) >= V
                                and 1h price change in band B (optionally 24h change cap).
Entry = open of the next candle (must be within 2 h). Exit after H hours (close), or TP/SL.
One signal per pool per 24 h (no double counting of the same pump).
Control = every hour in the same pools and period (survivorship cancels out in the comparison).
Thresholds are chosen on the first 60 % of time, reported once on the last 40 %.
"""
import bisect
import json
import statistics
import sys

FEE, SLIP = 0.3, 1.0                 # % per side; established pools with >= $100k liquidity
MIN_LIQ = 100_000
HORIZONS = (4, 12, 24, 72)
V_GRID = (3, 5, 10, 20)
B_GRID = ((-1.0, 0.0), (0.0, 0.05), (0.05, 0.15), (0.15, 0.4), (0.4, 99))


def k(fee=FEE, slip=SLIP):
    return ((1 - fee / 100) * (1 - slip / 100)) ** 2


def events(c, horizons=HORIZONS):
    """Per candle i: features + forward returns (gross multiples) from entry at next open."""
    ts = [x[0] for x in c]
    out = []
    for i in range(73, len(c) - 1):
        prev = [x[5] for x in c[i - 72:i] if x[5] > 0]
        if len(prev) < 24 or c[i - 1][4] <= 0:
            continue
        med = statistics.median(prev)
        if med <= 0:
            continue
        e = c[i + 1]
        if e[0] - c[i][0] > 7200 or e[1] <= 0:
            continue
        t24 = bisect.bisect_right(ts, c[i][0] - 86400) - 1
        fwd = {}
        for h in horizons:
            j = bisect.bisect_right(ts, e[0] + h * 3600) - 1
            if j <= i or ts[-1] < e[0] + h * 3600:          # not enough future data
                fwd = None
                break
            fwd[h] = c[j][4] / e[1]
        if fwd is None:
            continue
        j24 = bisect.bisect_right(ts, e[0] + 24 * 3600)
        path = c[i + 1:j24]
        out.append({"t": c[i][0], "vr": c[i][5] / med, "r1": c[i][4] / c[i - 1][4] - 1,
                    "r24": c[i][4] / c[t24][4] - 1 if t24 >= 0 and c[t24][4] > 0 else 0.0,
                    "fwd": fwd, "hi": [x[2] / e[1] for x in path], "lo": [x[3] / e[1] for x in path]})
    return out


def tp_sl(ev, tp, sl):
    for hi, lo in zip(ev["hi"], ev["lo"]):
        if lo <= sl:
            return sl                                    # conservative: stop checked first
        if hi >= tp:
            return tp
    return ev["fwd"][24]


def dedupe(evs, gap=86400):
    out, last = [], -1e18
    for e in sorted(evs, key=lambda x: x["t"]):
        if e["t"] - last >= gap:
            out.append(e)
            last = e["t"]
    return out


def stats(xs):
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "median": round(statistics.median(xs), 4), "mean": round(statistics.fmean(xs), 4),
            "win": round(sum(x > 0 for x in xs) / len(xs), 3)}


def main(path="data/surge-candles.json"):
    pools = json.load(open(path))["pools"]
    pools = {a: p for a, p in pools.items() if (p.get("liq") or MIN_LIQ) >= MIN_LIQ}
    per = {a: events(p["candles"]) for a, p in pools.items()}
    all_t = sorted(e["t"] for ev in per.values() for e in ev)
    if not all_t:
        print("no events")
        return
    cut = all_t[int(len(all_t) * 0.6)]
    K = k()
    nets = {}
    for a, p in pools.items():
        nets.setdefault(p["net"], 0)
        nets[p["net"]] += 1
    print(f"{len(pools)} pools {nets}; {len(all_t)} pool-hours; split at {cut}")

    def rets(evs, h):
        if h == "tp30_sl15":
            return [tp_sl(e, 1.3, 0.85) * K - 1 for e in evs]
        return [e["fwd"][h] * K - 1 for e in evs]

    for h in (4, 12, 24, 72, "tp30_sl15"):
        base_tr = [x for ev in per.values() for x in rets([e for e in ev if e["t"] < cut], h)]
        base_te = [x for ev in per.values() for x in rets([e for e in ev if e["t"] >= cut], h)]
        print(f"\n=== exit {h} ===  control (all hours) train {stats(base_tr)}  test {stats(base_te)}")
        res = []
        for v in V_GRID:
            for lo, hi in B_GRID:
                for cap in (None, 0.5):
                    def sig(e):
                        return e["vr"] >= v and lo <= e["r1"] < hi and (cap is None or e["r24"] < cap)
                    tr = [x for ev in per.values() for x in rets(dedupe([e for e in ev if e["t"] < cut and sig(e)]), h)]
                    te = [x for ev in per.values() for x in rets(dedupe([e for e in ev if e["t"] >= cut and sig(e)]), h)]
                    if len(tr) >= 30:
                        res.append((stats(tr), stats(te), f"vol>={v}x, 1h {lo:+.0%}..{hi:+.0%}" + (f", 24h<{cap:+.0%}" if cap else "")))
        res.sort(key=lambda x: x[0]["mean"], reverse=True)
        print(f"{len(res)} signal variants; top 4 by TRAIN mean -> TEST:")
        for tr, te, name in res[:4]:
            print(f"  {name}\n     train {tr}\n     test  {te}")
        pos = sum(1 for tr, te, _ in res if te.get("n", 0) >= 15 and te["mean"] > 0)
        print(f"  variants with test mean > 0 (n>=15): {pos} of {len(res)}")


if __name__ == "__main__":
    main(*sys.argv[1:])
