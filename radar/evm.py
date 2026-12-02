"""EVM chains (Elysium, Robinhood Chain, Base, BNB, …) through plain JSON-RPC.

One eth_getLogs call per block range finds every ERC-20 transfer INTO any tracked wallet.
Works with any provider (public RPC, Alchemy, Quicknode, Chainstack).
"""
from __future__ import annotations

import time

import requests

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
# ERC-4337 EntryPoint UserOperationEvent(userOpHash, sender indexed, paymaster indexed, …)
USEROP = "0x49628fd1471006c1482da88028e9ce4dbb080b815c9b0344d39e5a8e6ec1419f"
ZERO = "0x" + "0" * 40


def pad(addr: str) -> str:
    return "0x" + "0" * 24 + addr.lower()[2:]


def unpad(topic: str) -> str:
    return "0x" + topic[-40:].lower()


class EvmClient:
    def __init__(self, url: str, max_range: int = 2000, timeout: int = 30):
        self.url, self.max_range, self.timeout = url, max_range, timeout
        self._block_ts: dict[int, int] = {}

    def call(self, method: str, params: list, tries: int = 4):
        for i in range(tries):
            r = requests.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                              timeout=self.timeout)
            if r.status_code == 429:
                time.sleep(1.5 * (i + 1))
                continue
            r.raise_for_status()
            j = r.json()
            if "error" in j:
                raise RuntimeError(f"{method}: {j['error']}")
            return j["result"]
        raise RuntimeError(f"{method}: rate limited")

    def head(self) -> int:
        return int(self.call("eth_blockNumber", []), 16)

    def block_ts(self, n: int) -> int:
        if n not in self._block_ts:
            b = self.call("eth_getBlockByNumber", [hex(n), False])
            self._block_ts[n] = int(b["timestamp"], 16)
        return self._block_ts[n]

    def logs(self, frm: int, to: int, topics: list, address: str | None = None) -> list[dict]:
        """Chunked eth_getLogs. Shrinks the range automatically when the node says
        'too many results' (some nodes cap blocks, others cap the number of logs)."""
        out: list[dict] = []
        start, step = frm, self.max_range
        while start <= to:
            end = min(to, start + step - 1)
            f = {"fromBlock": hex(start), "toBlock": hex(end), "topics": topics}
            if address:
                f["address"] = address
            try:
                out.extend(self.call("eth_getLogs", [f]) or [])
            except RuntimeError as e:
                if step > 500 and any(k in str(e).lower() for k in ("limit", "exceed", "too many", "range")):
                    step = max(500, step // 4)
                    continue
                raise
            start = end + 1
            if step < self.max_range:
                step = min(self.max_range, step * 2)
        return out

    def receipt(self, txh: str) -> dict:
        return self.call("eth_getTransactionReceipt", [txh]) or {}

    def block_at(self, ts: int) -> int:
        """First block with timestamp >= ts (binary search)."""
        lo, hi = 1, self.head()
        while lo < hi:
            mid = (lo + hi) // 2
            if self.block_ts(mid) < ts:
                lo = mid + 1
            else:
                hi = mid
        return lo


def incoming_transfers(client: EvmClient, wallets: list[str], frm: int, to: int) -> list[dict]:
    """ERC-20 transfers into any of `wallets` in [frm, to]."""
    out: list[dict] = []
    ws = [w.lower() for w in wallets]
    for i in range(0, len(ws), 50):
        out.extend(client.logs(frm, to, [TRANSFER, None, [pad(w) for w in ws[i:i + 50]]]))
    return out


def early_transfers(client: EvmClient, token: str, start_ts: int, window_blocks: int) -> list[tuple[str, str]]:
    """(from, to) of the token's transfers in the first `window_blocks` blocks after start_ts."""
    start = client.block_at(start_ts)
    logs = client.logs(start, start + window_blocks, [TRANSFER], address=token)
    logs.sort(key=lambda l: (int(l["blockNumber"], 16), int(l.get("logIndex", "0x0"), 16)))
    return [(unpad(l["topics"][1]), unpad(l["topics"][2])) for l in logs if len(l.get("topics") or []) == 3]


def buys_from_receipt(receipt: dict, wallet: str, ignore: set[str]) -> list[str]:
    """Tokens `wallet` BOUGHT in this tx.

    Bought = received a token it did not also send, AND the wallet started the tx
    (it is tx.from, the ERC-4337 sender, or it paid with another token).
    Airdrops (wallet did nothing) are ignored.
    """
    w = wallet.lower()
    received, sent = set(), set()
    initiated = (receipt.get("from") or "").lower() == w
    for lg in receipt.get("logs") or []:
        t = lg.get("topics") or []
        if not t:
            continue
        if t[0] == TRANSFER and len(t) == 3:
            frm, to, token = unpad(t[1]), unpad(t[2]), (lg.get("address") or "").lower()
            if to == w and int(lg.get("data") or "0x0", 16) > 0:   # from ZERO = launchpad mint-on-buy
                received.add(token)
            if frm == w:
                sent.add(token)
        elif t[0] == USEROP and len(t) >= 3 and unpad(t[2]) == w:
            initiated = True
    if not (initiated or sent):
        return []
    return sorted(received - sent - ignore)
