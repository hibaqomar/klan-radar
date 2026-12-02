"""Finds coins that several clan members bought within a short window. Pure logic, no I/O."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class Buy:
    wallet: str
    clan: str
    mint: str        # "chain:token" so the same address on two chains never mixes
    ts: int          # unix seconds (on-chain block time)
    sig: str


@dataclass
class Signal:
    mint: str
    kind: str                      # "clan" or "multi-clan"
    clans: dict[str, int]          # clan -> distinct wallets that bought
    total_wallets: int
    first_buy_ts: int
    last_buy_ts: int
    wallets: list[str] = field(default_factory=list)


def detect(buys: list[Buy], now: int, sig_cfg: dict, last_alert: dict[str, int],
           ignore: set[str] | None = None) -> list[Signal]:
    window = int(sig_cfg["window_minutes"]) * 60
    cooldown = int(sig_cfg["cooldown_hours"]) * 3600
    min_same = int(sig_cfg["min_wallets_same_clan"])
    min_clans = int(sig_cfg["min_clans"])
    min_total = int(sig_cfg["min_total_wallets"])
    ignore = ignore or set()

    by_mint: dict[str, list[Buy]] = defaultdict(list)
    for b in buys:
        if now - window <= b.ts <= now and b.mint not in ignore:
            by_mint[b.mint].append(b)

    out: list[Signal] = []
    for mint, bs in by_mint.items():
        if now - last_alert.get(mint, -10**12) < cooldown:
            continue
        per_clan: dict[str, set[str]] = defaultdict(set)
        for b in bs:
            per_clan[b.clan].add(b.wallet)
        wallets = {b.wallet for b in bs}
        clan_hit = any(len(w) >= min_same for w in per_clan.values())
        multi_hit = len(per_clan) >= min_clans and len(wallets) >= min_total
        if not (clan_hit or multi_hit):
            continue
        out.append(Signal(
            mint=mint,
            kind="multi-clan" if len(per_clan) >= min_clans and multi_hit else "clan",
            clans={c: len(w) for c, w in sorted(per_clan.items(), key=lambda kv: -len(kv[1]))},
            total_wallets=len(wallets),
            first_buy_ts=min(b.ts for b in bs),
            last_buy_ts=max(b.ts for b in bs),
            wallets=sorted(wallets),
        ))
    return out
