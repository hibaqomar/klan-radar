"""What separated the revivals that kept pumping from those that dumped — using ONLY what was
visible at decision time. Two entry styles: right after the burst hour, or after a confirming
second hour. Rules are searched on the first 60 % of time and reported once on the rest.
"""
import bisect
import gzip
import json
import statistics as st
import sys

FEE, SLIP = 0.3, 2.0
MIN_VOL = 3000


def load(path):
    raw = open(path, "rb").read()
    return json.loads(gzip.decompress(raw) if path.endswith(".gz") else raw)["coins"]


def signals(coin):
    c = coin["candles"]
    if len(c) < 50:
        return []
    ts = [x[0] for x in c]
    out, last_sig = [], -1e18
    for i in range(1, len(c) - 2):
        t, o, hi, lo, cl, v = c[i]
        if v < MIN_VOL or o <= 0 or t - last_sig < 72 * 3600:
            continue
        a = bisect.bisect_left(ts, t - 168 * 3600)
        if t - c[0][0] < 72 * 3600:
            continue
        prior = {c[k][0]: c[k][5] for k in range(a, i)}
        hourly = [prior.get(t - h * 3600, 0.0) for h in range(1, 169)]
        med = st.median(hourly)
        if v < 20 * max(med, 50) or cl / o - 1 < 0.10:
            continue
        last_sig = t
        quiet = next((h for h in range(1, 169) if prior.get(t - h * 3600, 0) >= 1000), 169)
        ath = max(x[2] for x in c[:i]) if i else hi
        nxt = c[i + 1]
        f = {"t": t, "vol": v, "vr": v / max(med, 50), "r1": cl / o - 1, "wick": (hi - cl) / max(hi - lo, 1e-18),
             "quiet_h": quiet, "below_ath": cl / ath, "age_d": (t - coin["grad"]) / 86400,
             "r2": nxt[4] / nxt[1] - 1 if nxt[0] - t <= 7200 else None,
             "v2ratio": nxt[5] / v if nxt[0] - t <= 7200 else None}
        for name, k in (("now", i + 1), ("confirm", i + 2)):
            e = c[k]
            if e[0] - t > 3 * 3600 or e[1] <= 0:
                f[name] = None
                continue
            j = bisect.bisect_right(ts, e[0] + 72 * 3600)
            path = c[k:j]
            f[name] = {"peak24": max(x[2] for x in path if x[0] <= e[0] + 86400) / e[1],
                       "tp_sl": tp_sl(path, e[1]),
                       "sl50": tp_sl(path, e[1], 2.0, 0.5),
                       "tp3_sl50": tp_sl(path, e[1], 3.0, 0.5),
                       "half2_hold24": half_tp(path, e[1]),
                       "hold24": next((x[4] for x in reversed(path) if x[0] <= e[0] + 86400), path[0][4]) / e[1]}
        out.append(f)
    return out


def tp_sl(path, p0, tp=2.0, sl=0.7):
    for x in path:
        if x[3] / p0 <= sl:
            return sl
        if x[2] / p0 >= tp:
            return tp
    return path[-1][4] / p0


def half_tp(path, p0):
    """sell half at 2x, rest at 24 h close (no stop)"""
    end = path[0][0] + 86400
    last = next((x[4] for x in reversed(path) if x[0] <= end), path[0][4]) / p0
    hit = any(x[2] / p0 >= 2 for x in path if x[0] <= end)
    return 0.5 * 2 + 0.5 * last if hit else last


EXITS = ("tp_sl", "sl50", "tp3_sl50", "half2_hold24", "hold24")

FEATS = ["vol", "vr", "r1", "wick", "quiet_h", "below_ath", "age_d", "r2", "v2ratio"]


def main(path="data/revival2.json.gz"):
    K = ((1 - FEE / 100) * (1 - SLIP / 100)) ** 2
    coins = load(path)
    sig = [s for c in coins.values() if c.get("candles") for s in signals(c)]
    sig.sort(key=lambda s: s["t"])
    print(f"{sum(1 for c in coins.values() if c.get('candles'))} coins with data, {len(sig)} wake-up signals")
    if len(sig) < 40:
        return
    cut = sig[int(len(sig) * 0.6)]["t"]
    for entry in ("now", "confirm"):
        rows = [s for s in sig if s[entry]]
        tr = [s for s in rows if s["t"] < cut]
        te = [s for s in rows if s["t"] >= cut]

        def summ(xs):
            if not xs:
                return "n0"
            r = [x[entry]["tp_sl"] * K - 1 for x in xs]
            pk = [x[entry]["peak24"] for x in xs]
            return (f"n{len(xs)} net mean {st.fmean(r):+.2f} med {st.median(r):+.2f} win {sum(v > 0 for v in r) / len(r):.0%} "
                    f"| reached 2x within 24h: {sum(p >= 2 for p in pk) / len(pk):.0%}")
        print(f"\n=== entry {entry} (tp 2x / sl -30 %) ===\n  ALL train {summ(tr)}\n  ALL test  {summ(te)}")
        for ex in EXITS:
            a = [x[entry][ex] * K - 1 for x in tr]
            b = [x[entry][ex] * K - 1 for x in te]
            if a and b:
                print(f"  exit {ex:13s} train mean {st.fmean(a):+.2f} med {st.median(a):+.2f} | test mean {st.fmean(b):+.2f} "
                      f"med {st.median(b):+.2f} win {sum(v > 0 for v in b) / len(b):.0%} "
                      f"| test mean w/o best 2: {st.fmean(sorted(b)[:-2]) if len(b) > 3 else float('nan'):+.2f}")
        rules = []
        for f in FEATS:
            vals = sorted(s[f] for s in tr if s[f] is not None)
            if len(vals) < 20:
                continue
            for q in (0.2, 0.33, 0.5, 0.67, 0.8):
                th = vals[int(q * (len(vals) - 1))]
                for op in ("<=", ">="):
                    fn = (lambda s, f=f, th=th, op=op: s[f] is not None and (s[f] <= th if op == "<=" else s[f] >= th))
                    sub = [s for s in tr if fn(s)]
                    if len(sub) >= 15:
                        m = st.fmean(x[entry]["tp_sl"] * K - 1 for x in sub)
                        rules.append((m, f"{f} {op} {th:.3g}", fn))
        rules.sort(key=lambda z: -z[0])
        for m, name, fn in rules[:6]:
            print(f"  {name:22s} train {summ([s for s in tr if fn(s)])}\n  {'':22s} test  {summ([s for s in te if fn(s)])}")


if __name__ == "__main__":
    main(*sys.argv[1:])
