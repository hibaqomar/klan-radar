"""Second-wave rules on 5-min candles (data/dipbot5.json.gz), ~3 days per graduate.
All decisions use only bars closed before entry; entry = next bar open. Costs 2 % FOMO + 1 % slip per side.
Dead graduates (no pool / no candles) cannot trigger a breakout-type rule, so they do not bias these tests."""
import gzip, json, random, statistics as st, sys
K = ((1 - 0.02) * 0.99) ** 2
H = 3600

def load(p="data/dipbot5.json.gz"):
    return json.loads(gzip.decompress(open(p, "rb").read()))["coins"]

def exit_(cs, i0, e, mode):
    t0 = cs[i0][0]; pk = e; tp = False; val = 0.0; sold = 0.0
    for t, o, hi, lo, cl, v in cs[i0:]:
        if mode == "std":
            if not tp and lo <= e * .75: return val + (1 - sold) * .75
            if not tp and hi >= 2 * e: val += 1.0; sold = .5; tp = True; pk = hi
            if tp:
                pk = max(pk, hi)
                if lo <= pk * .6: return val + .5 * pk * .6 / e
        elif mode == "wide":
            if pk < e * 1.5 and lo <= e * .65: return .65
            pk = max(pk, hi)
            if pk >= e * 1.5 and lo <= pk * .5: return pk * .5 / e
        elif mode.startswith("hold"):
            if t - t0 >= int(mode[4:]) * H: return cl / e
    return val + (1 - sold) * cs[-1][4] / e

def signals(c, rule):
    cs = c["candles"]; g = c["grad"]
    for k in range(25, len(cs) - 1):
        t = cs[k][0]
        if t < g + 2 * H: continue
        prev = cs[:k]
        if rule == "newhigh":
            ath = max(x[2] for x in prev)
            mv = st.median(x[5] for x in prev[-24:])
            if cs[k][4] > ath * 1.05 and cs[k][5] >= 3 * max(mv, 1) and cs[k][5] >= 5000: return k
        elif rule.startswith("base"):
            n = int(rule[4:]) * 12
            if k < n + 1: continue
            b = cs[k - n:k]; hi = max(x[2] for x in b); lo = min(x[3] for x in b)
            if hi / lo > 1.6: continue
            mv = st.median(x[5] for x in b)
            if cs[k][4] > hi * 1.05 and cs[k][5] >= 4 * max(mv, 1) and cs[k][5] >= 5000: return k
        elif rule.startswith("alive"):
            hrs = int(rule[5:])
            if t >= g + hrs * H:
                vol = sum(x[5] for x in cs[:k + 1] if x[0] > t - H)
                return k if vol >= 20000 else None
    return None

def main():
    coins = load(); items = sorted((c for c in coins.values() if len(c["candles"]) > 30), key=lambda c: c["grad"])
    print(f"{len(coins)} graduates collected, {len(items)} with candles")
    random.seed(7)
    for rule in ("newhigh", "base2", "base4", "alive6", "alive12", "alive24"):
        for mode in ("std", "wide", "hold24"):
            xs = []; rnd = []
            for c in items:
                k = signals(c, rule)
                if k is None: continue
                cs = c["candles"]
                xs.append(exit_(cs, k + 1, cs[k + 1][1], mode) * K - 1)
                j = random.randrange(next((i for i, x in enumerate(cs) if x[0] >= c["grad"] + 2 * H), 1), len(cs) - 1)
                rnd.append(exit_(cs, j, cs[j][1], mode) * K - 1)
            if len(xs) < 8: print(rule, mode, "n", len(xs)); continue
            r = sorted(xs); h = len(xs) // 2
            print(f"{rule:8} {mode:6} n{len(xs):3} mean {st.fmean(xs):+.3f} med {st.median(xs):+.3f} win {sum(v > 0 for v in xs) / len(xs):.0%} "
                  f"w/o top3 {st.fmean(r[:-3]):+.3f} H1 {st.fmean(xs[:h]):+.3f} H2 {st.fmean(xs[h:]):+.3f} | random {st.fmean(rnd):+.3f}")

if __name__ == "__main__":
    main()
