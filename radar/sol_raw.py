"""Cheap Solana history via Helius RPC.

getTransactionsForAddress (Helius-only) returns an address's history oldest-first in one call
(10 credits per 100 full transactions). If the plan does not allow it, we fall back to standard
getSignaturesForAddress + getTransaction, which is still cheap for YOUNG coins (few transactions).

Buys are read from token balance changes (pre/postTokenBalances), so it works for every DEX,
launchpad, router and app (Fomo, Photon, Axiom, …) without knowing their programs.
"""
from __future__ import annotations

import time

import requests

RPC = "https://mainnet.helius-rpc.com"
SOL_MINT = "So11111111111111111111111111111111111111112"


class Helius:
    def __init__(self, key: str, rps: float = 8.0):
        self.key, self.min_gap, self.last = key, 1.0 / rps, 0.0
        self.gtfa_ok: bool | None = None          # None = not tried yet
        self.credits = 0                          # rough estimate, for the log

    def call(self, method: str, params: list, cost: int = 1):
        for i in range(6):
            wait = self.min_gap - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            try:
                r = requests.post(f"{RPC}/?api-key={self.key}",
                                  json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=60)
            except (requests.Timeout, requests.ConnectionError):
                time.sleep(3 * (i + 1))           # transient network trouble: retry
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(1.5 * (i + 1))
                continue
            r.raise_for_status()
            j = r.json()
            if "error" in j:
                raise RuntimeError(f"{method}: {j['error']}")
            self.credits += cost
            return j["result"]
        raise RuntimeError(f"{method}: rate limited / timed out")

    # ---- history ----
    def history(self, address: str, oldest_first: bool, limit: int, gte: int | None = None,
                lte: int | None = None) -> list[dict]:
        """Full transactions (jsonParsed). Uses getTransactionsForAddress when allowed."""
        if self.gtfa_ok is not False:
            try:
                out = self._gtfa(address, oldest_first, limit, gte, lte)
                self.gtfa_ok = True
                return out
            except RuntimeError as e:
                if self.gtfa_ok is None and any(k in str(e).lower() for k in ("plan", "not available", "method not found",
                                                                             "unauthorized", "forbidden", "-32601")):
                    print(f"[helius] getTransactionsForAddress not available on this plan – using fallback ({e})")
                    self.gtfa_ok = False
                else:
                    raise
        return self._fallback(address, oldest_first, limit, gte, lte)

    def _gtfa(self, address, oldest_first, limit, gte, lte):
        out, token = [], None
        while len(out) < limit:
            opts = {"transactionDetails": "full", "sortOrder": "asc" if oldest_first else "desc",
                    "limit": min(100, limit - len(out)), "encoding": "jsonParsed",
                    "maxSupportedTransactionVersion": 1}
            flt = {}
            if gte or lte:
                flt["blockTime"] = {k: v for k, v in (("gte", gte), ("lte", lte)) if v}
            if flt:
                opts["filters"] = flt
            if token:
                opts["paginationToken"] = token
            res = self.call("getTransactionsForAddress", [address, opts], cost=10)
            data = (res or {}).get("data") or []
            out += data
            token = (res or {}).get("paginationToken")
            if not token or not data:
                break
        return out

    def _fallback(self, address, oldest_first, limit, gte, lte, max_pages: int = 20):
        sigs, before = [], None
        for _ in range(max_pages):
            opts = {"limit": 1000}
            if before:
                opts["before"] = before
            batch = self.call("getSignaturesForAddress", [address, opts]) or []
            for s in batch:
                bt = s.get("blockTime") or 0
                if s.get("err") or (lte and bt > lte):
                    continue
                if gte and bt < gte:
                    continue
                sigs.append(s["signature"])
            if len(batch) < 1000 or (gte and batch and (batch[-1].get("blockTime") or 0) < gte):
                break
            if not oldest_first and len(sigs) >= limit:
                break
            before = batch[-1]["signature"]
        else:
            if oldest_first:
                return []                         # too long a history to reach the start cheaply
        sigs = list(reversed(sigs))[:limit] if oldest_first else sigs[:limit]
        out = []
        for s in sigs:
            tx = self.call("getTransaction", [s, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}])
            if tx:
                out.append(tx)
        return out


# ---- parsing (pure) ----
def balance_deltas(tx: dict) -> dict[tuple[str, str], float]:
    """(owner, mint) -> change in token amount in this transaction."""
    meta = tx.get("meta") or {}
    d: dict[tuple[str, str], float] = {}
    for sign, key in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for b in meta.get(key) or []:
            owner, mint = b.get("owner"), b.get("mint")
            amt = float(((b.get("uiTokenAmount") or {}).get("uiAmount")) or 0)
            if owner and mint:
                d[(owner, mint)] = d.get((owner, mint), 0.0) + sign * amt
    return d


def tx_time(tx: dict) -> int:
    return int(tx.get("blockTime") or 0)


def ok(tx: dict) -> bool:
    return not ((tx.get("meta") or {}).get("err"))


def sol_delta(tx: dict, owner: str) -> float:
    """Native SOL change of `owner` (lamports -> SOL), 0 if owner not in the account list."""
    meta = tx.get("meta") or {}
    keys = [k.get("pubkey") if isinstance(k, dict) else k
            for k in (((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or [])]
    if owner not in keys:
        return 0.0
    i = keys.index(owner)
    pre, post = meta.get("preBalances") or [], meta.get("postBalances") or []
    return ((post[i] if i < len(post) else 0) - (pre[i] if i < len(pre) else 0)) / 1e9


def wallet_buys(tx: dict, wallet: str, quote: set[str]) -> list[str]:
    """Mints `wallet` bought in tx: its balance of a non-quote token went up and it paid
    (SOL went down or a quote token went down). Airdrops (nothing paid) are ignored."""
    if not ok(tx):
        return []
    d = balance_deltas(tx)
    got = [m for (o, m), v in d.items() if o == wallet and v > 0 and m not in quote]
    if not got:
        return []
    paid = sol_delta(tx, wallet) < -0.0005 or any(o == wallet and m in quote and v < 0 for (o, m), v in d.items())
    return sorted(got) if paid else []


def early_buyers_from_txs(txs: list[dict], mint: str, first_n: int) -> list[str]:
    """Owners whose balance of `mint` went UP in the earliest transactions, in order.
    Owners that later hand the token to many others (pools, launchpads) are excluded."""
    order, seen, senders = [], set(), {}
    for tx in sorted((t for t in txs if ok(t)), key=tx_time):
        d = balance_deltas(tx)
        ups = [o for (o, m), v in d.items() if m == mint and v > 0]
        downs = [o for (o, m), v in d.items() if m == mint and v < 0]
        for o in downs:
            senders.setdefault(o, set()).update(ups)
        for o in ups:
            if o not in seen:
                seen.add(o)
                order.append(o)
    distributors = {o for o, s in senders.items() if len(s) >= 3}
    return [o for o in order if o not in distributors][:first_n]
