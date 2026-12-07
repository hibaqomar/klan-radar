"""Who bought the coins that later pumped? For every graduate in data/dipbot.json.gz (outcome known
from 1-min candles), record the creator, the early buyers (first 200 txs from launch) and the buyers
right before graduation (last 200 txs). Saved to data/winwallets.json.gz for offline pattern search.
"""
from __future__ import annotations

import gzip
import json
import os
import time
from pathlib import Path

from . import sol_raw
from .coinfeat_sol import _keys, flows


def _log(m):
    print(m, flush=True)


def buyers(txs, mint):
    out = {}
    for ts, o, tok, sol in flows(txs, mint):
        if tok > 0 and sol < -0.001:
            b = out.setdefault(o, [ts, 0.0])
            b[0] = min(b[0], ts)
            b[1] += -sol
    return [[w, int(t), round(s, 4)] for w, (t, s) in sorted(out.items(), key=lambda kv: kv[1][0])]


def run(key: str, log=_log):
    dry = bool(os.environ.get("DRY_RUN"))
    src = json.loads(gzip.decompress(Path("data/dipbot.json.gz").read_bytes()))["coins"]
    out_p = Path("data/winwallets-dry.json.gz" if dry else "data/winwallets.json.gz")
    data = json.loads(gzip.decompress(out_p.read_bytes())) if out_p.exists() else {}
    h = sol_raw.Helius(key)
    t_end = time.time() + (6 if dry else 300) * 60
    todo = [m for m, v in src.items() if v.get("candles") and m not in data]
    if dry:
        todo = todo[:15]
    for i, m in enumerate(todo):
        if time.time() > t_end:
            log("time budget reached – saving")
            break
        g = src[m]["grad"]
        try:
            early = h.history(m, oldest_first=True, limit=200)
            if not early:
                continue
            pre = h.history(m, oldest_first=False, limit=200, gte=sol_raw.tx_time(early[0]), lte=g)
        except Exception as e:
            log(f"{m[:8]}: {str(e)[:80]}")
            continue
        data[m] = {"grad": g, "launch": sol_raw.tx_time(early[0]), "creator": (_keys(early[0]) or [None])[0],
                   "early": buyers(early, m), "pre": buyers(pre, m)}
        if (i + 1) % 50 == 0:
            out_p.write_bytes(gzip.compress(json.dumps(data, separators=(",", ":")).encode()))
            log(f"{len(data)} coins, credits ≈ {h.credits}")
    out_p.write_bytes(gzip.compress(json.dumps(data, separators=(",", ":")).encode()))
    log(f"done: {len(data)} coins, credits ≈ {h.credits}, file {out_p.stat().st_size / 1e6:.1f} MB")
