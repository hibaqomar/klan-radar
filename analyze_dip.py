"""'Buy after a sharp drop' on a survivorship-safe meme-coin sample (data/surge-cg2.json.gz).

Universe: random sample of ALL CoinGecko meme coins (incl. ones that later crashed).
A signal only counts if the coin's market cap AT THE SIGNAL is within [MCAP_MIN, MCAP_MAX].
Signal: price fell >= DROP over the last 3 h. Entry at the next hourly price. One per coin per 24 h.
Split 60/40 by time. Reported net of fee + slippage, with/without the 3 best, median, weekly.
"""
import gzip
import json
import statistics as st
import sys

FEE = 0.3
MCAP_MIN, MCAP_MAX = 1e6, 3e8


def load(path):
    raw = open(path, "rb").read()
    return json.loads(gzip.decompress(raw) if path.endswith(".gz") else raw)["coins"]


def series(c):
    m = {}
    for key, i in (("prices", 0), ("vols", 1), ("mcaps", 2)):
        for t, v in c.get(key) or []:
            t = t // 1000 if t > 1e11 else t
            m.setdefault(int(t // 3600), [None, None, None])[i] = v
    return [(h, *vals) for h, vals in sorted(m.items()) if vals[0]]


def events(s, global_end):
    idx = {h: i for i, (h, *_rest) in enumerate(s)}
    out = []
    for h, p, v, mc in s:
        j3, e = idx.get(h - 3), idx.get(h + 1)
        if j3 is None or e is None or not mc or not (MCAP_MIN <= mc <= MCAP_MAX):
            continue
        p0 = s[e][1]
        fwd = {}
        for k in (4, 24, 72):
            jj = idx.get(h + 1 + k)
            fwd[k] = s[jj][1] / p0 if jj is not None else None
        if any(x is None for x in fwd.values()):
            if h + 73 > global_end:
                continue                                   # not enough future data yet
            dead = s[-1][0] < global_end - 48              # coin stopped being priced = delisted / died
            for k in fwd:
                if fwd[k] is None:
                    nearest = max((x for x in s if x[0] <= h + 1 + k), key=lambda x: x[0])
                    fwd[k] = (0.0 if dead and nearest[0] == s[-1][0] else nearest[1] / p0)
        out.append({"t": h, "r3": p / s[j3][1] - 1, "burst": (v / s[j3][2] - 1) if v and s[j3][2] else 0, "fwd": fwd,
                    "mc": mc})
    return out


def dedupe(evs, gap=24):
    out, last = [], -10**9
    for e in evs:
        if e["t"] - last >= gap:
            out.append(e)
            last = e["t"]
    return out


def main(path="data/surge-cg2.json.gz"):
    coins = load(path)
    ser = {k: series(c) for k, c in coins.items()}
    gend = max(s[-1][0] for s in ser.values() if s)
    per = {k: events(s, gend) for k, s in ser.items() if s}
    per = {k: v for k, v in per.items() if v}
    allt = sorted(e["t"] for v in per.values() for e in v)
    cut = allt[int(len(allt) * 0.6)]
    print(f"{len(coins)} coins sampled, {len(per)} with hours in the market-cap band, {len(allt)} coin-hours")
    ctrl = {h: (st.fmean(e["fwd"][h] - 1 for v in per.values() for e in v if e["t"] < cut),
                st.fmean(e["fwd"][h] - 1 for v in per.values() for e in v if e["t"] >= cut)) for h in (4, 24, 72)}
    print("control gross mean (train, test):", {h: tuple(round(x, 4) for x in c) for h, c in ctrl.items()})
    for drop in (-0.2, -0.3):
        picks = [e for v in per.values() for e in dedupe([e for e in v if e["r3"] <= drop])]
        print(f"\n### 3h drop <= {drop:.0%}: {len(picks)} signals in {sum(1 for v in per.values() if any(e['r3'] <= drop for e in v))} coins")
        for slip in (0.5, 1.5, 3.0):
            K = ((1 - FEE / 100) * (1 - slip / 100)) ** 2
            for h in (24, 72):
                line = []
                for part in ("train", "test"):
                    r = sorted(e["fwd"][h] * K - 1 for e in picks if (e["t"] < cut) == (part == "train"))
                    if len(r) < 5:
                        line.append(f"{part} n{len(r)}")
                        continue
                    line.append(f"{part} n{len(r)} mean {st.fmean(r):+.3f} w/o top3 {st.fmean(r[:-3]):+.3f} "
                                f"med {st.median(r):+.3f} win {sum(x > 0 for x in r) / len(r):.0%}")
                print(f"  slip {slip}% hold {h}h | " + " | ".join(line))
        K = ((1 - FEE / 100) * (1 - 1.5 / 100)) ** 2
        wk = {}
        for e in picks:
            wk.setdefault(e["t"] // 168, []).append(e["fwd"][24] * K - 1)
        print("  weekly 24h mean (slip 1.5%):", " ".join(f"{st.fmean(v):+.2f}({len(v)})" for _, v in sorted(wk.items())))


if __name__ == "__main__":
    main(*sys.argv[1:])
