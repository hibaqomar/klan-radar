"""Daily candles for liquid coins from Coinbase Exchange's public API (no key; works from US runners).
GET /products/{PAIR}/candles?granularity=86400&start&end -> [time, low, high, open, close, volume], max 300 rows.
"""
from __future__ import annotations

import gzip
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

API = "https://api.exchange.coinbase.com"
COINS = ["BTC", "ETH", "SOL", "XRP", "ADA", "DOGE", "AVAX", "LINK", "DOT", "LTC", "BCH", "UNI", "ATOM",
         "XLM", "AAVE", "FIL", "NEAR", "ETC", "SHIB", "ALGO", "MATIC", "POL"]


def candles(pair: str, start: int, end: int):
    out, t = {}, start
    while t < end:
        t2 = min(t + 299 * 86400, end)
        for attempt in range(5):
            r = requests.get(f"{API}/products/{pair}/candles", timeout=30, headers={"User-Agent": "klan-radar"},
                             params={"granularity": 86400,
                                     "start": datetime.fromtimestamp(t, timezone.utc).isoformat(),
                                     "end": datetime.fromtimestamp(t2, timezone.utc).isoformat()})
            if r.status_code == 429:
                time.sleep(2 * (attempt + 1))
                continue
            break
        if r.status_code == 404:
            return None
        r.raise_for_status()
        for row in r.json():
            out[int(row[0])] = [int(row[0]), row[3], row[2], row[1], row[4], row[5]]   # t, o, h, l, c, v
        t = t2
        time.sleep(0.35)
    return [out[k] for k in sorted(out)]


def run(log=print):
    coins = COINS[:2] if os.environ.get("DRY_RUN") else COINS
    start = int(datetime(2018, 1, 1, tzinfo=timezone.utc).timestamp())
    end = int(time.time()) // 86400 * 86400
    data = {}
    for c in coins:
        cs = candles(f"{c}-USD", start, end)
        if not cs:
            log(f"{c}: not on Coinbase")
            continue
        data[c] = cs
        log(f"{c}: {len(cs)} days, {datetime.fromtimestamp(cs[0][0], timezone.utc):%Y-%m-%d} -> "
            f"{datetime.fromtimestamp(cs[-1][0], timezone.utc):%Y-%m-%d}, last close {cs[-1][4]}")
    path = Path("data/majors-dry.json.gz" if os.environ.get("DRY_RUN") else "data/majors.json.gz")
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(data).encode()))
    log(f"saved {path} ({path.stat().st_size / 1e6:.2f} MB)")
