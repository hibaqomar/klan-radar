"""Price GMGN callouts (logged from the callout radar in the user's browser) 1h/6h/24h after the call.
Input  data/callouts.json : {"handle|mint": {h, mint, sym, mc, hold, ts}}
Output data/callouts_priced.json : same keys + {entry, r1h, r6h, r24h, max24h, dd24h} (multiples vs entry).
Entry = open of the first 5-min bar at/after the call (no lookahead). Only calls >= 24h old are priced."""
import json, sys, time
from pathlib import Path
from .research_sol import Gecko

H = 3600


def outcome(bars, ts):
    bars = sorted(bars)
    i = next((k for k, b in enumerate(bars) if b[0] >= ts), None)
    if i is None or bars[i][0] > ts + 1800:
        return None
    e = bars[i][1]
    if not e:
        return None
    def at(h):
        xs = [b for b in bars[i:] if b[0] <= ts + h * H]
        return xs[-1][4] / e if xs else None
    win = [b for b in bars[i:] if b[0] <= ts + 24 * H]
    return {"entry": e, "r1h": at(1), "r6h": at(6), "r24h": at(24),
            "max24h": max(b[2] for b in win) / e, "dd24h": min(b[3] for b in win) / e}


def run(budget_min=60):
    src = json.loads(Path("data/callouts.json").read_text())
    p = Path("data/callouts_priced.json")
    out = json.loads(p.read_text()) if p.exists() else {}
    g = Gecko(pause=2.1)
    pools = {}
    end = time.time() + budget_min * 60
    todo = [k for k, v in src.items() if k not in out and v["ts"] < time.time() - 24 * H - 600]
    print(f"{len(src)} callouts, {len(out)} priced, {len(todo)} to price", flush=True)
    for n, k in enumerate(todo, 1):
        if time.time() > end:
            break
        if n % 50 == 0:
            p.write_text(json.dumps(out))
            print(f"{n}/{len(todo)} (gecko calls {g.calls}, 429s {g.throttled})", flush=True)
        v = src[k]; m = v["mint"]
        try:
            if m not in pools:
                d = g.get(f"/networks/solana/tokens/{m}/pools", {"page": 1}).get("data") or []
                pools[m] = d[0]["attributes"]["address"] if d else None
            if not pools[m]:
                out[k] = {**v, "dead": True}; continue
            j = g.get(f"/networks/solana/pools/{pools[m]}/ohlcv/minute",
                      {"aggregate": 5, "limit": 320, "before_timestamp": v["ts"] + 25 * H, "currency": "usd"})
            rows = (((j.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
            o = outcome([[int(x[0]), *map(float, x[1:6])] for x in rows], v["ts"])
            out[k] = {**v, **(o or {"nodata": True})}
        except Exception as e:
            print(k, str(e)[:80], flush=True)
    p.write_text(json.dumps(out))
    print(f"priced total {len(out)}", flush=True)


if __name__ == "__main__":
    run(*(float(a) for a in sys.argv[1:]))
