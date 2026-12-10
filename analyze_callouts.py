"""Do GMGN callers have repeatable skill? Per-caller results of following their calls (entry next 5-min bar).
Costs 2 % FOMO + 1 % slippage per side. Exit = 24h close (also shows 6h and 24h peak).
Skill test: rank callers on their EARLIER calls, then score only their LATER calls (no lookahead)."""
import json, statistics as st
from collections import defaultdict
K = ((1 - .02) * .99) ** 2

def main():
    d = [v for v in json.load(open("data/callouts_priced.json")).values()]
    ok = [v for v in d if v.get("r24h")]
    dead = sum(1 for v in d if v.get("dead") or v.get("nodata"))
    print(f"{len(d)} priced calls, {len(ok)} with prices, {dead} dead/no data (counted as -100% below)")
    r = lambda v: (v["r24h"] * K - 1) if v.get("r24h") else -1.0
    allr = [r(v) for v in d]
    print(f"follow every call, hold 24h: mean {st.fmean(allr):+.3f} median {st.median(allr):+.3f} "
          f"hit 2x peak {sum(v.get('max24h', 0) >= 2 for v in d) / len(d):.0%}")
    by = defaultdict(list)
    for v in sorted(d, key=lambda v: v["ts"]):
        by[v["h"]].append(v)
    rows = sorted(((h, len(xs), st.fmean(r(x) for x in xs), sum(x.get("max24h", 0) >= 2 for x in xs)) for h, xs in by.items() if len(xs) >= 3),
                  key=lambda t: -t[2])
    print("callers with >=3 calls (name, n, mean 24h, n hit 2x):")
    for t in rows[:15]:
        print(f"  {t[0]:20} n{t[1]:3} {t[2]:+.2f} {t[3]}")
    # out-of-sample: first half of each caller's calls ranks them, second half is scored
    good, rest = [], []
    for h, xs in by.items():
        if len(xs) < 4: continue
        a, b = xs[: len(xs) // 2], xs[len(xs) // 2:]
        (good if st.fmean(r(x) for x in a) > 0 else rest).extend(r(x) for x in b)
    if good and rest:
        print(f"out-of-sample: later calls of callers who were good early: n{len(good)} mean {st.fmean(good):+.3f} "
              f"| others n{len(rest)} mean {st.fmean(rest):+.3f}")

if __name__ == "__main__":
    main()
