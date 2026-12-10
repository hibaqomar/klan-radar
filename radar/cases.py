"""Fetch hourly + 5-min candles for specific pools (case studies)."""
import json
import sys
from pathlib import Path

from .research_sol import Gecko


def run(specs):
    g = Gecko(pause=2.5)
    out = {}
    for spec in specs:
        net, pool = spec.split(":")
        res = {}
        if net.endswith("-tok"):
            net = net[:-4]
            pj = g.get(f"/networks/{net}/tokens/{pool}/pools", {})
            pools = [x["attributes"]["address"] for x in (pj.get("data") or [])]
            res["pools"] = pools
            if not pools:
                out[spec] = res; continue
            pool = pools[0]
        for tf, agg, lim in (("hour", 1, 400), ("minute", 5, 600), ("minute", 1, 1000)):
            j = g.get(f"/networks/{net}/pools/{pool}/ohlcv/{tf}", {"aggregate": agg, "limit": lim, "currency": "usd"})
            res[f"{tf}{agg}"] = sorted((((j.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or [])
        out[spec] = res
        print(spec, {k: len(v) for k, v in res.items()}, flush=True)
    Path("data").mkdir(exist_ok=True)
    Path("data/cases.json").write_text(json.dumps(out))


if __name__ == "__main__":
    run(sys.argv[1:])
