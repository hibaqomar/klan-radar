"""'Dormant coin wakes up' backtest on data/revival.json (unbiased older pump.fun graduates).

Signal at the close of hour i:
  dormant: median hourly USD volume over the prior 7 days (missing hours = 0) <= D
  burst:   volume_i >= X * max(median, 50) and volume_i >= MIN_VOL
  move:    hour-i price change >= R
Entry = open of the next candle (within 2 h), i.e. AFTER the burst hour is known.
Exits: fixed 6/24/72 h, or take-profit / stop-loss on hourly highs/lows (stop checked first).
Thresholds chosen on the first 60 % of time; the rest is the test. Costs: fee + slippage both ways.
"""
import bisect
import json
import statistics as st
import sys

FEE, SLIP = 0.3, 2.0
D_GRID = (500, 2000, 10000)
X_GRID = (20, 50, 200)
R_GRID = (0.1, 0.3, 1.0)
MIN_VOL = 5000
EXITS = (6, 24, 72, "tp2_sl30", "tp3_sl40")


def events(c):
    if len(c) < 200:
        return []
    ts = [x[0] for x in c]
    out = []
    for i in range(1, len(c) - 1):
        t = c[i][0]
        lo = bisect.bisect_left(ts, t - 168 * 3600)
        if t - c[0][0] < 168 * 3600:
            continue
        vols = {c[k][0]: c[k][5] for k in range(lo, i)}
        hourly = [vols.get(t - h * 3600, 0.0) for h in range(1, 169)]
        med = st.median(hourly)
        v = c[i][5]
        if v < MIN_VOL or c[i][1] <= 0:
            continue
        e = c[i + 1]
        if e[0] - t > 7200 or e[1] <= 0:
            continue
        j_end = bisect.bisect_right(ts, e[0] + 72 * 3600)
        path = c[i + 1:j_end]
        if not path or ts[-1] < e[0] + 72 * 3600:
            continue
        fwd = {}
        for h in (6, 24, 72):
            j = bisect.bisect_right(ts, e[0] + h * 3600) - 1
            fwd[h] = c[j][4] / e[1]
        out.append({"t": t, "med": med, "vr": v / max(med, 50.0), "r1": c[i][4] / c[i][1] - 1,
                    "fwd": fwd, "hi": [x[2] / e[1] for x in path], "lo": [x[3] / e[1] for x in path]})
    return out


def exit_x(e, how):
    if isinstance(how, int):
        return e["fwd"][how]
    tp, sl = (2.0, 0.7) if how == "tp2_sl30" else (3.0, 0.6)
    for hi, lo in zip(e["hi"], e["lo"]):
        if lo <= sl:
            return sl
        if hi >= tp:
            return tp
    return e["fwd"][72]


def main(path="data/revival.json", slip=SLIP):
    K = ((1 - FEE / 100) * (1 - float(slip) / 100)) ** 2
    import gzip
    raw = open(path, "rb").read()
    coins = json.loads(gzip.decompress(raw) if path.endswith(".gz") else raw)["coins"]
    with_c = {m: c for m, c in coins.items() if c.get("candles")}
    per = {m: events(c["candles"]) for m, c in with_c.items()}
    allt = sorted(c["candles"][-1][0] for c in with_c.values())
    t_all = sorted(e["t"] for v in per.values() for e in v)
    print(f"{len(coins)} coins sampled, {len(with_c)} with any trading data, "
          f"{sum(1 for v in per.values() if v)} with >= 1 candidate hour")
    if not t_all:
        return
    cut = t_all[int(len(t_all) * 0.6)]
    res = []
    for d in D_GRID:
        for x in X_GRID:
            for r in R_GRID:
                def sig(e):
                    return e["med"] <= d and e["vr"] >= x and e["r1"] >= r
                picks = []
                for v in per.values():               # first signal per coin per 72 h
                    last = -1e18
                    for e in v:
                        if sig(e) and e["t"] - last >= 72 * 3600:
                            picks.append(e)
                            last = e["t"]
                tr = [e for e in picks if e["t"] < cut]
                te = [e for e in picks if e["t"] >= cut]
                if len(tr) < 15:
                    continue
                for how in EXITS:
                    a = [exit_x(e, how) * K - 1 for e in tr]
                    b = [exit_x(e, how) * K - 1 for e in te]
                    res.append({"rule": f"dormant<=${d} vol>={x}x 1h>={r:+.0%}", "exit": how,
                                "tr": (len(a), st.fmean(a), st.median(a)),
                                "te": (len(b), st.fmean(b) if b else None, st.median(b) if b else None,
                                       sum(v > 0 for v in b) / len(b) if b else None)})
    res.sort(key=lambda z: -z["tr"][1])
    print(f"{len(res)} rule x exit combos; top 8 by TRAIN mean (net of {FEE}+{slip}% per side):")
    for z in res[:8]:
        n, m, md = z["tr"]
        print(f"  {z['rule']:34s} exit {str(z['exit']):9s} train n{n} mean {m:+.2f} med {md:+.2f} | "
              f"test n{z['te'][0]} mean {z['te'][1] if z['te'][1] is None else round(z['te'][1], 2)} "
              f"med {None if z['te'][2] is None else round(z['te'][2], 2)} win {z['te'][3]}")
    good = [z for z in res if z["te"][0] >= 10]
    print(f"combos with test n>=10: {len(good)}; positive test mean: {sum(z['te'][1] > 0 for z in good)}; "
          f"positive test median: {sum(z['te'][2] > 0 for z in good)}")


if __name__ == "__main__":
    main(*sys.argv[1:])
