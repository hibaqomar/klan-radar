"""Price, liquidity, trading activity and pair info from the public DexScreener API (no key)."""
from __future__ import annotations

import requests

BASE = "https://api.dexscreener.com"


def best_pairs(dex_chain: str, tokens: list[str]) -> dict[str, dict]:
    """token -> info for its most liquid pair (keys lowercased for EVM). Tokens without a pair are left out."""
    out: dict[str, dict] = {}
    for i in range(0, len(tokens), 30):          # endpoint takes up to 30 addresses
        chunk = tokens[i:i + 30]
        r = requests.get(f"{BASE}/tokens/v1/{dex_chain}/{','.join(chunk)}", timeout=30)
        r.raise_for_status()
        pairs = r.json()
        if isinstance(pairs, dict):
            pairs = pairs.get("pairs") or []
        out.update(pick_best(pairs or [], set(chunk), dex_chain))
    return out


def _key(addr: str | None) -> str:
    a = addr or ""
    return a.lower() if a.startswith("0x") else a


def pick_best(pairs: list[dict], tokens: set[str], dex_chain: str = "solana") -> dict[str, dict]:
    want = {_key(t) for t in tokens}
    best: dict[str, dict] = {}
    for p in pairs:
        base = p.get("baseToken") or {}
        tok = _key(base.get("address"))
        if tok not in want or p.get("priceUsd") in (None, ""):
            continue
        liq = float(((p.get("liquidity") or {}).get("usd")) or 0)
        created = p.get("pairCreatedAt")
        first = min(x for x in (created, (best.get(tok) or {}).get("first_pair_created_at")) if x) \
            if (created or (best.get(tok) or {}).get("first_pair_created_at")) else None
        if tok in best and best[tok]["liquidity_usd"] >= liq:
            best[tok]["first_pair_created_at"] = first
            continue
        tx = p.get("txns") or {}
        best[tok] = {
            "price_usd": float(p["priceUsd"]),
            "liquidity_usd": liq,
            "fdv": p.get("fdv"),
            "symbol": base.get("symbol") or "?",
            "name": base.get("name") or "",
            "pair_created_at": created,
            "first_pair_created_at": first,       # token launch ≈ its oldest pair
            "price_change": p.get("priceChange") or {},
            "buys_h1": (tx.get("h1") or {}).get("buys", 0), "sells_h1": (tx.get("h1") or {}).get("sells", 0),
            "buys_h6": (tx.get("h6") or {}).get("buys", 0), "sells_h6": (tx.get("h6") or {}).get("sells", 0),
            "volume_h24": (p.get("volume") or {}).get("h24"),
            "url": p.get("url") or f"https://dexscreener.com/{dex_chain}/{tok}",
        }
    return best
