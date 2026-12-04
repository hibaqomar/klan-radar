"""Hourly price + rolling-24h volume (90 days) for CoinGecko meme-category small caps.

Cleaner universe than DEX top-pool lists (no tokenized stocks / pegged / wash pairs).
CoinGecko 'total_volumes' are rolling 24 h volumes; the analysis derives hourly bursts from them.
"""
from __future__ import annotations

import gzip
import json
import random
import time
from pathlib import Path

import requests

CG = "https://api.coingecko.com/api/v3"


def _log(m):
    print(m, flush=True)


class CG_:
    def __init__(self, pause=6.5):
        self.pause, self.last, self.calls, self.throttled = pause, 0.0, 0, 0

    def get(self, path, params):
        for i in range(8):
            w = self.pause - (time.time() - self.last)
            if w > 0:
                time.sleep(w)
            self.last = time.time()
            self.calls += 1
            r = requests.get(CG + path, params=params, timeout=30, headers={"accept": "application/json"})
            if r.status_code == 429:
                self.throttled += 1
                time.sleep(30 * (i + 1))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError("coingecko rate limited")


def run(cfg: dict, log=_log, path=None):
    r = cfg["surge_cg"]
    path = path or r.get("path", "data/surge-cg.json")
    g = CG_()
    p = Path(path)
    gz = path.endswith(".gz")

    def save(d):
        b = json.dumps(d, separators=(",", ":")).encode()
        p.write_bytes(gzip.compress(b, 6) if gz else b)

    def rnd(series):
        return [[int(t // 1000), float(f"{v:.6g}")] for t, v in (series or [])]

    data = (json.loads(gzip.decompress(p.read_bytes()) if gz else p.read_text())
            if p.exists() else {"coins": {}})
    t_end = time.time() + float(r.get("budget_min", 280)) * 60
    coins = []
    for page in range(1, int(r["pages"]) + 1):
        rows = g.get("/coins/markets", {"vs_currency": "usd", "category": r["category"], "order": "market_cap_desc",
                                        "per_page": 250, "page": page})
        coins += [c for c in rows if r["mcap_min"] <= (c.get("market_cap") or 0) <= r["mcap_max"]]
    if r.get("sample"):
        coins = random.Random(int(r.get("seed", 3))).sample(coins, min(len(coins), int(r["sample"])))
    log(f"{len(coins)} meme coins with market cap in range")
    for c in coins:
        if time.time() > t_end:
            log("time budget reached – saving, run again to continue")
            break
        if c["id"] in data["coins"]:
            continue
        try:
            j = g.get(f"/coins/{c['id']}/market_chart", {"vs_currency": "usd", "days": 90})
        except Exception as e:
            log(f"{c['id']}: {str(e)[:80]}")
            continue
        data["coins"][c["id"]] = {"symbol": c["symbol"], "mcap": c.get("market_cap"),
                                  "prices": rnd(j.get("prices")), "vols": rnd(j.get("total_volumes")),
                                  "mcaps": rnd(j.get("market_caps")) if r.get("keep_mcaps") else None}
        if len(data["coins"]) % 50 == 0:
            save(data)
            log(f"{len(data['coins'])} coins saved (calls {g.calls}, 429s {g.throttled})")
    save(data)
    log(f"done: {len(data['coins'])} coins")
