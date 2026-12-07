"""Do the same wallets / groups / devs show up in the coins that pumped? Strict time split.

Outcome per graduate (data/dipbot.json.gz, 1-min candles): peak within 6 h after graduation+10 min,
relative to the price at graduation+10 min (the earliest a buyer could act on this information).
Train = first 60 % by graduation time: find wallets that were early/pre-grad buyers in >= MIN_COINS
coins with a win rate >= LIFT x base and >= 2 wins (excluding wallets in > 10 % of all coins = bots).
Test = last 40 %: winner rate of coins where >= k such wallets bought, vs. all test coins.
Placebo: the same procedure with shuffled train labels, 20 times -> how much 'edge' appears by chance.
Also: repeat creators (devs) and wallet pairs that buy together ('clans').
"""
import gzip
import json
import random
import statistics as st
import sys
from collections import Counter, defaultdict

WIN_X = 3.0
MIN_COINS, LIFT = 3, 2.0


def load(p):
    return json.loads(gzip.decompress(open(p, "rb").read()))


def labels(coins):
    out = {}
    for m, v in coins.items():
        cs, g = v.get("candles") or [], v["grad"]
        i = next((k for k, x in enumerate(cs) if x[0] >= g + 600), None)
        if i is None or cs[i][0] > g + 3600:
            continue
        p0 = cs[i][1]
        out[m] = max(x[2] for x in cs[i:] if x[0] <= cs[i][0] + 6 * 3600) / p0
    return out


def wallet_sets(w, which):
    s = set()
    if "early" in which:
        s |= {b[0] for b in w["early"][:60]}
    if "pre" in which:
        s |= {b[0] for b in w["pre"]}
    s.discard(w.get("creator"))
    return s


def pick_smart(train, lab, sets, base):
    seen, wins = Counter(), Counter()
    for m in train:
        for x in sets[m]:
            seen[x] += 1
            wins[x] += lab[m] >= WIN_X
    too_common = len(train) * 0.10
    return {x for x, n in seen.items() if n >= MIN_COINS and n <= too_common and wins[x] >= 2
            and wins[x] / n >= LIFT * base}


def test_rate(test, lab, sets, smart, k):
    hit = [m for m in test if len(sets[m] & smart) >= k]
    if not hit:
        return 0, None, None
    return len(hit), sum(lab[m] >= WIN_X for m in hit) / len(hit), st.median(lab[m] for m in hit)


def main(ww="data/winwallets.json.gz", dip="data/dipbot.json.gz"):
    W = load(ww)
    lab = {m: x for m, x in labels(load(dip)["coins"]).items() if m in W}
    ms = sorted(lab, key=lambda m: W[m]["grad"])
    cut = int(len(ms) * 0.6)
    train, test = ms[:cut], ms[cut:]
    base_tr = sum(lab[m] >= WIN_X for m in train) / len(train)
    base_te = sum(lab[m] >= WIN_X for m in test) / len(test)
    print(f"{len(ms)} graduates with buyers + outcome; winners (>= {WIN_X}x within 6 h): "
          f"train {base_tr:.1%} of {len(train)}, test {base_te:.1%} of {len(test)}")
    rng = random.Random(1)
    for which in (("early",), ("pre",), ("early", "pre")):
        sets = {m: wallet_sets(W[m], which) for m in ms}
        smart = pick_smart(train, lab, sets, base_tr)
        line = f"\n[{'+'.join(which)} buyers] smart wallets found in train: {len(smart)}"
        print(line)
        for k in (1, 2, 3):
            n, r, med = test_rate(test, lab, sets, smart, k)
            print(f"  TEST coins with >= {k} smart buyers: n={n}  winner rate {('%.1f%%' % (100 * r)) if r is not None else '-'}"
                  f"  (base {base_te:.1%})  median peak {('x%.2f' % med) if med else '-'}")
        # placebo: shuffled labels in train
        pl = []
        for _ in range(20):
            sh = dict(zip(train, rng.sample([lab[m] for m in train], len(train))))
            sh.update({m: lab[m] for m in test})
            sm = pick_smart(train, sh, sets, base_tr)
            n, r, _ = test_rate(test, lab, sets, sm, 1)
            pl.append((len(sm), r if r is not None else base_te, n))
        print(f"  PLACEBO (random labels): smart wallets {st.mean(p[0] for p in pl):.0f} on avg, "
              f"test winner rate with >=1 of them {st.mean(p[1] for p in pl):.1%} (n~{st.mean(p[2] for p in pl):.0f})")
    # devs
    by_dev = defaultdict(list)
    for m in ms:
        by_dev[W[m].get("creator")].append(m)
    rep = {d: v for d, v in by_dev.items() if d and len(v) >= 2}
    print(f"\n[creators] {len(rep)} devs launched >= 2 of these graduates")
    later_after_win = [lab[v[i]] for v in rep.values() for i in range(1, len(v)) if any(lab[x] >= WIN_X for x in v[:i])]
    later_after_loss = [lab[v[i]] for v in rep.values() for i in range(1, len(v)) if not any(lab[x] >= WIN_X for x in v[:i])]
    for name, xs in (("next coin of a dev who had a winner", later_after_win), ("next coin of a dev without", later_after_loss)):
        if xs:
            print(f"  {name}: n={len(xs)} winner rate {sum(x >= WIN_X for x in xs) / len(xs):.0%}")
    # clans: pairs that bought together in >= 3 train coins
    sets = {m: wallet_sets(W[m], ("early", "pre")) for m in ms}
    pair_n, pair_w = Counter(), Counter()
    common = Counter(x for m in train for x in sets[m])
    for m in train:
        xs = sorted(x for x in sets[m] if common[x] <= len(train) * 0.10 and common[x] >= 3)
        for i in range(len(xs)):
            for j in range(i + 1, len(xs)):
                pair_n[(xs[i], xs[j])] += 1
                pair_w[(xs[i], xs[j])] += lab[m] >= WIN_X
    clans = [p for p, n in pair_n.items() if n >= 3]
    good = {p for p in clans if pair_w[p] / pair_n[p] >= LIFT * base_tr and pair_w[p] >= 2}
    hit = [m for m in test if any(a in sets[m] and b in sets[m] for a, b in good)]
    print(f"\n[clans] wallet pairs buying together in >= 3 train coins: {len(clans)}; with winner lift: {len(good)}")
    if hit:
        print(f"  TEST coins where such a pair bought: n={len(hit)} winner rate "
              f"{sum(lab[m] >= WIN_X for m in hit) / len(hit):.1%} (base {base_te:.1%})")
    else:
        print("  TEST: no coin with such a pair")


if __name__ == "__main__":
    main(*sys.argv[1:])
