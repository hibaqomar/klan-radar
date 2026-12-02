"""Offline pattern search on data/coinfeat-solana.json with a strict time split.

Rules are chosen on the oldest 65 % of coins only, then evaluated ONCE on the newest 35 %.
Returns are after fee + slippage both ways; a coin with no trades after the mark counts as -100 %.
"""
import itertools
import json
import statistics
import sys

FEE, SLIP = 0.5, 2.0
K = ((1 - FEE / 100) * (1 - SLIP / 100)) ** 2
FEATS = ["ttg_min", "early_buyers_60s", "bundle_pct", "creator_buy_pct", "early100_span_s", "pre_span_s",
         "pre_buyers", "pre_sellers", "buy_ratio", "pre_buy_sol", "top_buyer_share", "big_buy_share",
         "median_buy_sol", "hour_utc"]
MIN_TRAIN = 60


def ret(row, h):
    if h == "tp2_sl50":                         # sell at 2x or at -50 % (whichever first), else at 6 h
        a, b = row.get("min_to_2x"), row.get("min_to_half")
        if a is not None and (b is None or a < b):
            x = 2.0
        elif b is not None:
            x = 0.5
        else:
            x = row["x_6h"]
        return x * K - 1
    return row[f"x_{h}"] * K - 1


def stats(rows, h):
    rs = [ret(r, h) for r in rows]
    if not rs:
        return {"n": 0}
    return {"n": len(rs), "median": round(statistics.median(rs), 3), "mean": round(statistics.fmean(rs), 3),
            "win": round(sum(x > 0 for x in rs) / len(rs), 3), "2x": round(sum(x >= 1 for x in rs) / len(rs), 3),
            "dead": round(sum(x <= -0.9 for x in rs) / len(rs), 3)}


def rules_for(train):
    out = []
    for f in FEATS:
        vals = sorted(r[f] for r in train if r.get(f) is not None)
        if len(vals) < 50:
            continue
        for q in (0.1, 0.2, 0.3, 0.5, 0.7, 0.8, 0.9):
            t = vals[int(q * (len(vals) - 1))]
            out.append((f"{f} <= {t:.4g}", lambda r, f=f, t=t: r.get(f) is not None and r[f] <= t))
            out.append((f"{f} >= {t:.4g}", lambda r, f=f, t=t: r.get(f) is not None and r[f] >= t))
    out.append(("creator_sold", lambda r: r["creator_sold"]))
    out.append(("not creator_sold", lambda r: not r["creator_sold"]))
    return out


def main(path="data/coinfeat-solana.json"):
    rows = sorted((r for r in json.load(open(path))["rows"] if r.get("src") == "gecko"), key=lambda r: r["grad"])
    cut = int(len(rows) * 0.65)
    train, test = rows[:cut], rows[cut:]
    print(f"{len(rows)} coins; train {len(train)}, test {len(test)}")
    for h in ("1h", "6h", "24h", "tp2_sl50"):
        print(f"\n=== horizon {h} ===  baseline train {stats(train, h)}  test {stats(test, h)}")
        singles = rules_for(train)
        scored = []
        for name, fn in singles:
            sub = [r for r in train if fn(r)]
            if len(sub) >= MIN_TRAIN:
                s = stats(sub, h)
                scored.append((s["median"], s["mean"], name, fn, s))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        top = scored[:12]
        pairs = []
        for (a, b) in itertools.combinations(top, 2):
            if a[2].split()[0] == b[2].split()[0]:
                continue
            fn = (lambda r, f1=a[3], f2=b[3]: f1(r) and f2(r))
            sub = [r for r in train if fn(r)]
            if len(sub) >= 40:
                s = stats(sub, h)
                pairs.append((s["median"], s["mean"], f"{a[2]} AND {b[2]}", fn, s))
        cand = sorted(scored + pairs, key=lambda x: (x[0], x[1]), reverse=True)
        print(f"tried {len(scored)} single + {len(pairs)} pair rules; top 5 by TRAIN median, then TEST:")
        for m, mean, name, fn, s in cand[:5]:
            print(f"  {name}\n     train {s}\n     test  {stats([r for r in test if fn(r)], h)}")


if __name__ == "__main__":
    main(*sys.argv[1:])
