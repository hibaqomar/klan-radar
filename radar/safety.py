"""Scam filter. RED = no Telegram alert (still measured, so you can see if the filter is right).
YELLOW = alert, with the warnings listed. GREEN = no red flags found (NOT a guarantee)."""
from __future__ import annotations

import time

import requests

GOPLUS = "https://api.gopluslabs.io/api/v1"


def assess(info: dict, now: int, cfg: dict, solana_auth: dict | None = None,
           goplus: dict | None = None) -> tuple[str, list[str]]:
    red: list[str] = []
    yellow: list[str] = []
    liq = float(info.get("liquidity_usd") or 0)
    fdv = float(info.get("fdv") or 0)

    if liq < float(cfg.get("min_liquidity_usd", 20000)):
        red.append(f"likviditet bare ${liq:,.0f}")
    b1, s1, b6, s6 = (int(info.get(k) or 0) for k in ("buys_h1", "sells_h1", "buys_h6", "sells_h6"))
    if (b1 >= 15 and s1 == 0) or (b6 >= 30 and s6 == 0):
        red.append("mange kjøp, null salg – mulig honeypot (kan ikke selges)")
    elif b6 >= 30 and s6 / max(b6, 1) < 0.05:
        yellow.append("nesten ingen salg – sjekk at den kan selges")
    if fdv > 0 and liq / fdv < float(cfg.get("min_liq_to_fdv", 0.02)):
        yellow.append(f"tynn likviditet mot verdi ({liq / fdv * 100:.1f} % av FDV)")
    created = info.get("first_pair_created_at") or info.get("pair_created_at")
    if created:
        age_min = (now - created / 1000) / 60
        if age_min < float(cfg.get("young_minutes", 15)):
            yellow.append(f"helt ny ({age_min:.0f} min gammel)")
    h1 = float((info.get("price_change") or {}).get("h1") or 0)
    if h1 > float(cfg.get("pumped_h1_pct", 300)):
        yellow.append(f"allerede +{h1:.0f} % siste time")

    if solana_auth:
        if solana_auth.get("freeze_authority"):
            red.append("utvikler kan fryse tokens (freeze authority)")
        if solana_auth.get("mint_authority"):
            yellow.append("utvikler kan lage flere tokens (mint authority)")

    if goplus:
        g = lambda k: str(goplus.get(k, "")) == "1"
        tax = lambda k: float(goplus.get(k) or 0)
        if g("is_honeypot") or g("cannot_sell_all"):
            red.append("GoPlus: honeypot / kan ikke selge alt")
        if tax("buy_tax") > 0.10 or tax("sell_tax") > 0.10:
            red.append(f"GoPlus: høy skatt (kjøp {tax('buy_tax') * 100:.0f} %, salg {tax('sell_tax') * 100:.0f} %)")
        if g("owner_change_balance"):
            red.append("GoPlus: eier kan endre saldoer")
        if g("is_mintable") or g("hidden_owner"):
            yellow.append("GoPlus: kan mintes / skjult eier")
        if str(goplus.get("is_open_source", "1")) == "0":
            yellow.append("GoPlus: kontrakten er ikke verifisert")
    elif solana_auth is None:
        yellow.append("kontrakten er ikke sikkerhetssjekket (ingen GoPlus-data for denne kjeden)")

    level = "red" if red else ("yellow" if yellow else "green")
    return level, red + yellow


def goplus_token(chain_kind: str, goplus_id: str | int | None, token: str) -> dict | None:
    """Optional free check. Returns None if unsupported/unavailable – never blocks the bot."""
    try:
        if chain_kind == "solana":
            r = requests.get(f"{GOPLUS}/solana/token_security", params={"contract_addresses": token}, timeout=15)
        elif goplus_id:
            r = requests.get(f"{GOPLUS}/token_security/{goplus_id}",
                             params={"contract_addresses": token}, timeout=15)
        else:
            return None
        j = r.json()
        res = (j or {}).get("result") or {}
        return res.get(token) or res.get(token.lower()) or None
    except Exception:
        return None


def now() -> int:
    return int(time.time())
