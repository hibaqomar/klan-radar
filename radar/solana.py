"""Solana via Helius: wallet swaps -> buy events, token authority checks, early buyers."""
from __future__ import annotations

import time

import requests

HELIUS_API = "https://api.helius.xyz"
HELIUS_RPC = "https://mainnet.helius-rpc.com"


def fetch_wallet_txs(base_url: str, api_key: str, wallet: str, limit: int) -> list[dict]:
    """Latest parsed transactions for one wallet (newest first)."""
    url = f"{base_url.rstrip('/')}/v0/addresses/{wallet}/transactions"
    r = requests.get(url, params={"api-key": api_key, "limit": limit}, timeout=30)
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, list) else []


def extract_buys(tx: dict, wallet: str, quote_mints: set[str]) -> list[str]:
    """Return the mints this wallet BOUGHT in this transaction.

    A buy = the wallet received a non-quote token AND paid for it
    (sent SOL, sent a quote token, or Helius tagged the tx as a swap).
    Works with gasless apps where someone else pays the fee.
    Airdrops/spam (token received, nothing paid) are ignored.
    """
    if tx.get("transactionError"):
        return []
    tts = tx.get("tokenTransfers") or []
    nts = tx.get("nativeTransfers") or []

    received = {
        t.get("mint")
        for t in tts
        if t.get("toUserAccount") == wallet
        and t.get("mint")
        and t.get("mint") not in quote_mints
        and _num(t.get("tokenAmount")) > 0
    }
    if not received:
        return []

    sent_tokens = {t.get("mint") for t in tts if t.get("fromUserAccount") == wallet}
    paid_sol = any(n.get("fromUserAccount") == wallet and _num(n.get("amount")) > 0 for n in nts)
    paid_quote = bool(sent_tokens & quote_mints)
    tagged_swap = "SWAP" in str(tx.get("type") or "").upper()

    if not (paid_sol or paid_quote or tagged_swap):
        return []
    # A token both sent and received in the same tx is a route hop, not a buy.
    return sorted(m for m in received - sent_tokens if m)


# ---------- RPC helpers (Helius) ----------
def rpc(api_key: str, method: str, params: list, tries: int = 4):
    for i in range(tries):
        r = requests.post(f"{HELIUS_RPC}/?api-key={api_key}",
                          json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=30)
        if r.status_code == 429:
            time.sleep(1.5 * (i + 1))
            continue
        r.raise_for_status()
        j = r.json()
        if "error" in j:
            raise RuntimeError(f"{method}: {j['error']}")
        return j["result"]
    raise RuntimeError(f"{method}: rate limited")


def mint_authorities(api_key: str, mint: str) -> dict:
    """{'mint_authority': str|None, 'freeze_authority': str|None}"""
    res = rpc(api_key, "getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    info = (((res or {}).get("value") or {}).get("data") or {}).get("parsed", {}).get("info", {})
    return {"mint_authority": info.get("mintAuthority"), "freeze_authority": info.get("freezeAuthority")}


def oldest_signatures(api_key: str, address: str, max_pages: int, want: int) -> list[str] | None:
    """Oldest `want` signatures for an address, oldest first.
    Returns None if history is longer than max_pages*1000 (token too busy to scan cheaply)."""
    before = None
    pages: list[list[str]] = []
    for _ in range(max_pages):
        opts = {"limit": 1000}
        if before:
            opts["before"] = before
        batch = rpc(api_key, "getSignaturesForAddress", [address, opts]) or []
        sigs = [b["signature"] for b in batch if not b.get("err")]
        if sigs:
            pages.append(sigs)
        if len(batch) < 1000:
            allsigs = [s for p in pages for s in p]   # newest -> oldest
            return list(reversed(allsigs))[:want]
        before = batch[-1]["signature"]
    return None


def parse_transactions(api_key: str, signatures: list[str]) -> list[dict]:
    out: list[dict] = []
    for i in range(0, len(signatures), 100):
        r = requests.post(f"{HELIUS_API}/v0/transactions?api-key={api_key}",
                          json={"transactions": signatures[i:i + 100]}, timeout=60)
        r.raise_for_status()
        out.extend(r.json() or [])
    return out


def early_buyers(api_key: str, mint: str, want_txs: int = 400, max_pages: int = 5) -> list[str] | None:
    """Distinct wallets that received `mint` in its earliest transactions, in order.
    Distributors (pools/routers that hand the token to many wallets) are removed."""
    sigs = oldest_signatures(api_key, mint, max_pages, want_txs)
    if sigs is None:
        return None
    txs = parse_transactions(api_key, sigs)
    transfers = []
    for tx in sorted(txs, key=lambda t: t.get("timestamp") or 0):
        if tx.get("transactionError"):
            continue
        for t in tx.get("tokenTransfers") or []:
            if t.get("mint") == mint and _num(t.get("tokenAmount")) > 0:
                transfers.append((t.get("fromUserAccount"), t.get("toUserAccount")))
    return receivers_excluding_distributors(transfers)


def receivers_excluding_distributors(transfers: list[tuple[str | None, str | None]],
                                     distributor_min: int = 3) -> list[str]:
    """Ordered distinct receivers; drop anyone who SENT to >= distributor_min different wallets
    (pools, routers, the deployer) and empty/zero addresses."""
    sent_to: dict[str, set[str]] = {}
    for f, t in transfers:
        if f and t:
            sent_to.setdefault(f, set()).add(t)
    distributors = {a for a, s in sent_to.items() if len(s) >= distributor_min}
    seen, out = set(), []
    for _, t in transfers:
        if not t or t in distributors or t in seen or set(t) <= {"0", "x"} or t.lower() == "0x" + "0" * 40:
            continue
        seen.add(t)
        out.append(t)
    return out


def _num(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0
