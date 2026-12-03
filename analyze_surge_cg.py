"""Volume-burst backtest on CoinGecko meme small caps (data/surge-cg.json), strict time split.

At hour t (hourly points): burst = rolling-24h volume growth over the last 3 h
(e.g. 1.0 = the last 3 h added as much as a whole normal day), plus the price move over 3 h.
Entry at the NEXT hourly price (1 h late, conservative). Exits: +4/24/72 h or TP/SL on hourly closes.
Reported: gross excess over control (all hours, same coins/period) and net after costs.
"""
import json
import statistics as st
import sys

FEE, SLIP = 0.3, 0.5
BURSTS = (0.3, 0.5, 1.0, 2.0)
BANDS = ((-1, 0), (0, 0.05), (0.05, 0.15), (0.15, 0.4), (0.4, 99))
HS = (4, 24, 72)


def series(c):
    """Align to hourly grid; returns list of (t, price, vol24)."""
    pv = {}
    for t, p in c["prices"] or []:
        pv.setdefault(int(t // 3_600_000), [None, None])[0] = p
    for t, v in c["vols"] or []:
        pv.setdefault(int(t // 3_600_000), [None, None])[1] = v
    return [(h, a, b) for h, (a, b) in sorted(pv.items()) if a and b]


def events(s):
    idx = {h: i for i, (h, _, _) in enumerate(s)}
    out = []
    for i, (h, p, v) in enumerate(s):
        j3, j24 = idx.get(h - 3), idx.get(h - 24)
        e = idx.get(h + 1)
        if j3 is None or j24 is None or e is None or s[j3][2] <= 0:
            continue
        p0 = s[e][1]
        fwd, path = {}, []
        for k in range(1, 73):
            jj = idx.get(h + 1 + k)
            if jj is not None:
                path.append(s[jj][1] / p0)
            if k in HS:
                fwd[k] = path[-1] if path else None
        if any(fwd.get(x) is None for x in HS):
            continue
        out.append({"t": h, "burst": v / s[j3][2] - 1, "r3": p / s[j3][1] - 1, "r24": p / s[j24][1] - 1,
                    "fwd": fwd, "path": path[:24]})
    return out


def exit_x(e, h):
    if h == "tp20_sl10":
        for x in e["path"]:
            if x <= 0.9:
                return 0.9
            if x >= 1.2:
                return 1.2
        return e["fwd"][24]
    return e["fwd"][h]


def dedupe(evs, gap=24):
    out, last = [], -10**9
    for e in evs:
        if e["t"] - last >= gap:
            out.append(e)
            last = e["t"]
    return out


def main(path="data/surge-cg.json", slip=SLIP):
    slip = float(slip)
    K = ((1 - FEE / 100) * (1 - slip / 100)) ** 2
    coins = json.load(open(path))["coins"]
    per = {k: events(series(c)) for k, c in coins.items()}
    per = {k: v for k, v in per.items() if len(v) > 200}
    allt = sorted(e["t"] for v in per.values() for e in v)
    cut = allt[int(len(allt) * 0.6)]
    print(f"{len(per)} coins, {len(allt)} coin-hours; costs {FEE}+{slip}% per side")
    for h in (4, 24, 72, "tp20_sl10"):
        ctr = [exit_x(e, h) - 1 for v in per.values() for e in v if e["t"] < cut]
        cte = [exit_x(e, h) - 1 for v in per.values() for e in v if e["t"] >= cut]
        mtr, mte = st.fmean(ctr), st.fmean(cte)
        print(f"\n== exit {h}: control gross mean train {mtr:+.4f}, test {mte:+.4f}")
        res = []
        for b in BURSTS:
            for lo, hi in BANDS:
                for cap in (None, 0.5):
                    def sig(e):
                        return e["burst"] >= b and lo <= e["r3"] < hi and (cap is None or e["r24"] < cap)
                    tr = [exit_x(e, h) for v in per.values() for e in dedupe([e for e in v if e["t"] < cut and sig(e)])]
                    te = [exit_x(e, h) for v in per.values() for e in dedupe([e for e in v if e["t"] >= cut and sig(e)])]
                    if len(tr) >= 40 and len(te) >= 20:
                        res.append({"name": f"burst>={b:.0%} 3h {lo:+.0%}..{hi:+.0%}" + (", 24h<+50%" if cap else ""),
                                    "ex_tr": st.fmean(tr) - 1 - mtr, "ex_te": st.fmean(te) - 1 - mte,
                                    "net_te": st.fmean([x * K - 1 for x in te]),
                                    "med_net_te": st.median([x * K - 1 for x in te]),
                                    "win_te": sum(x * K > 1 for x in te) / len(te), "n": (len(tr), len(te))})
        res.sort(key=lambda r: -r["ex_tr"])
        for r in res[:5]:
            print(f"  {r['name']:38s} excess train {r['ex_tr']:+.3f} | test {r['ex_te']:+.3f} | net test mean "
                  f"{r['net_te']:+.3f} median {r['med_net_te']:+.3f} win {r['win_te']:.0%} n{r['n']}")
        if res:
            top = res[: max(1, len(res) // 4)]
            print(f"  top-quarter by train: mean test excess {st.fmean(r['ex_te'] for r in top):+.4f}; "
                  f"variants with positive test excess {sum(r['ex_te'] > 0 for r in res)}/{len(res)}; "
                  f"positive net test mean {sum(r['net_te'] > 0 for r in res)}/{len(res)}")


if __name__ == "__main__":
    main(*sys.argv[1:])
