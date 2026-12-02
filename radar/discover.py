"""Group finder: build your own 'clans' from public on-chain data.

1. Seeds = coins that already went up a lot (you list them, and/or trending pools from GeckoTerminal).
2. For each seed, find the wallets that bought it EARLY.
3. Wallets that were early in several of the same seeds = a group (same people, or people
   who follow each other). Those groups are what KLAN-RADAR then watches.
Pure logic is in cluster(); the I/O helpers are small and replaceable.
"""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations

import requests

GECKO = "https://api.geckoterminal.com/api/v2"


def trending_seeds(network: str, min_gain_pct: float, min_liq: float, limit: int = 20) -> list[str]:
    """Base-token addresses of trending pools that already gained >= min_gain_pct in 24 h."""
    r = requests.get(f"{GECKO}/networks/{network}/trending_pools", params={"page": 1}, timeout=30)
    r.raise_for_status()
    out = []
    for p in (r.json().get("data") or [])[:limit]:
        a = p.get("attributes") or {}
        gain = float(((a.get("price_change_percentage") or {}).get("h24")) or 0)
        liq = float(a.get("reserve_in_usd") or 0)
        base = (((p.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
        addr = base.split("_", 1)[1] if "_" in base else ""
        if addr and gain >= min_gain_pct and liq >= min_liq:
            out.append(addr)
    return out


def cluster(early: dict[str, list[str]], min_hits: int = 2, min_common: int = 2,
            min_group: int = 3, max_share: float = 0.6, first_n: int = 50) -> dict:
    """early: seed -> ordered early buyers.  Returns groups + lone 'smart' wallets.

    - only the first `first_n` buyers of each seed count as early
    - wallets early in > max_share of seeds are bots/routers and dropped (when >= 5 seeds)
    - an edge joins two wallets early together in >= min_common seeds
    - a group is a connected set of >= min_group wallets
    """
    hits: dict[str, set[str]] = defaultdict(set)
    for seed, buyers in early.items():
        for w in buyers[:first_n]:
            hits[w].add(seed)
    n_seeds = len(early)
    if n_seeds >= 5:
        hits = {w: s for w, s in hits.items() if len(s) / n_seeds <= max_share}
    cand = {w: s for w, s in hits.items() if len(s) >= min_hits}

    adj: dict[str, set[str]] = defaultdict(set)
    for a, b in combinations(sorted(cand), 2):
        if len(cand[a] & cand[b]) >= min_common:
            adj[a].add(b)
            adj[b].add(a)

    seen, groups = set(), []
    for w in sorted(adj):
        if w in seen:
            continue
        stack, comp = [w], set()
        while stack:
            x = stack.pop()
            if x in comp:
                continue
            comp.add(x)
            stack.extend(adj[x] - comp)
        seen |= comp
        if len(comp) >= min_group:
            seeds = set.union(*(cand[x] for x in comp))
            groups.append({"wallets": sorted(comp, key=lambda x: -len(cand[x])),
                           "seeds": sorted(seeds), "strength": round(
                               sum(len(adj[x] & comp) for x in comp) / (len(comp) * (len(comp) - 1)), 2)})
    groups.sort(key=lambda g: (-len(g["seeds"]), -len(g["wallets"])))
    grouped = {w for g in groups for w in g["wallets"]}
    lone = sorted(((w, len(s)) for w, s in cand.items() if w not in grouped and len(s) >= min_hits + 1),
                  key=lambda x: -x[1])
    return {"groups": groups, "smart_wallets": [w for w, _ in lone], "seeds": n_seeds,
            "candidates": len(cand)}
