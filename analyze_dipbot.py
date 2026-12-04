"""Simulate the 'Grok desk' rule (master prompt parts 5-7) on 1-min candles after graduation.

Scanner : pass at pool age >= 10 min if 1h change <= +200 % (from the first candle); drop at 60 min.
          (liquidity >= $20k: graduation pools start around there; top-10 / holder data are not
          available historically -> NOT applied, which makes the test more permissive.)
Executor: dip entry within 30 min after pass: close <= high10 * 0.85 and >= high10 * 0.65
          (deeper = 'crash', skip). Buy at the next minute's open. No dip in 30 min = skip.
Exit    : stop -25 % (checked first, on the low) · at 2x sell 50 % (on the high), then trail 40 %
          from the peak · 3 h open and < +5 % = sell ('dead money') · data end = sell at last close.
Costs   : FOMO fee 2 % per side (their $5-$47.50 band) + slippage per side (1 % default).
Baseline: buy at pass time with the same exits.
"""
import gzip
import json
import statistics as st
import sys


def load(path):
    return json.loads(gzip.decompress(open(path, "rb").read()))["coins"]


def manage(cs, i0, entry):
    """Walk candles from index i0 (entry candle). Returns gross multiple of the whole position."""
    stop, tp_done, peak, sold, value = entry * 0.75, False, entry, 0.0, 0.0
    t0 = cs[i0][0]
    for t, o, hi, lo, cl, v in cs[i0:]:
        if lo <= stop:                                   # stop first (conservative)
            return value + (1 - sold) * (stop / entry)
        if not tp_done and hi >= 2 * entry:
            value += 0.5 * 2.0
            sold, tp_done, peak = 0.5, True, max(peak, hi)
        if tp_done:
            peak = max(peak, hi)
            if lo <= peak * 0.6:
                return value + (1 - sold) * (peak * 0.6 / entry)
        if t - t0 >= 3 * 3600 and not tp_done and cl < entry * 1.05:
            return value + (1 - sold) * (cl / entry)
    return value + (1 - sold) * (cs[-1][4] / entry)


def simulate(coin):
    cs = coin["candles"]
    if len(cs) < 15:
        return None, None
    grad = coin["grad"]
    first = cs[0][1]
    pi = next((i for i, c in enumerate(cs) if c[0] >= grad + 600), None)
    if pi is None or cs[pi][0] > grad + 3600:
        return None, None
    if first > 0 and cs[pi][4] / first - 1 > 2.0:
        return "chase", None
    base = manage(cs, pi + 1, cs[pi + 1][1]) if pi + 1 < len(cs) else None
    for k in range(pi, len(cs) - 1):
        if cs[k][0] > cs[pi][0] + 1800:
            return ("no dip", base)
        hi10 = max(c[2] for c in cs[max(0, k - 9):k + 1])
        cl = cs[k][4]
        if cl <= hi10 * 0.65:
            return ("crash", base)
        if cl <= hi10 * 0.85:
            e = cs[k + 1][1]
            return (manage(cs, k + 1, e), base)
    return ("no dip", base)


def main(path="data/dipbot.json.gz", slip=1.0):
    K = ((1 - 0.02) * (1 - float(slip) / 100)) ** 2
    coins = load(path)
    with_c = {m: c for m, c in coins.items() if c.get("candles")}
    res = {m: simulate(c) for m, c in with_c.items()}
    trades = sorted((c["grad"], r[0]) for m, c in with_c.items() for r in [res[m]] if isinstance(r[0], float))
    base = sorted((c["grad"], r[1]) for m, c in with_c.items() for r in [res[m]] if isinstance(r[1], float))
    skips = {}
    for r in res.values():
        if isinstance(r[0], str):
            skips[r[0]] = skips.get(r[0], 0) + 1
    src = {}
    for c in coins.values():
        k = (c.get("src") or ("dex" if c.get("pool") else "none")) + ("+data" if c.get("candles") else "")
        src[k] = src.get(k, 0) + 1
    print(f"{len(coins)} graduations sampled, {len(with_c)} with 1-min data {src}; trades {len(trades)}, skips {skips}")
    print("  NB: graduations with no pool/candles anywhere are not tradable in the test (likely dead -> favours the rule)")

    def rep(name, xs):
        r = sorted(x * K - 1 for _, x in xs)
        if not r:
            print(f"  {name}: none")
            return
        half = len(r) // 2
        print(f"  {name}: n{len(r)} mean {st.fmean(r):+.3f} median {st.median(r):+.3f} win {sum(v > 0 for v in r) / len(r):.0%} "
              f"| w/o best 3 {st.fmean(r[:-3]) if len(r) > 5 else float('nan'):+.3f} | "
              f"hit 2x {sum(x >= 1.4 for _, x in xs) / len(xs):.0%} | stopped {sum(abs(x - 0.75) < 1e-9 for _, x in xs) / len(xs):.0%}")
    print(f"costs: FOMO 2% + slippage {slip}% per side")
    rep("DIP RULE (all)", trades)
    rep("DIP RULE first half (time)", trades[: len(trades) // 2])
    rep("DIP RULE second half (time)", trades[len(trades) // 2:])
    rep("BASELINE buy at pass", base)
    bank = 36.42
    for _, x in trades:                                  # sized like Brain: 12 % of cash per trade
        bank += bank * 0.12 * (x * K - 1)
    print(f"  $36.42 compounded at 12 % per trade over all {len(trades)} trades -> ${bank:.2f}")


if __name__ == "__main__":
    main(*sys.argv[1:])
