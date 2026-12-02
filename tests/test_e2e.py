"""Full flow with fake Solana, a fake Elysium RPC, fake DexScreener and Telegram."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main
from radar import evm, prices, solana, telegram

W1, W2, W3 = ("0x" + c * 40 for c in "123")
POOL = "0x" + "9" * 40
EMEME = "0x" + "e" * 40

CFG = {
    "chains": {
        "solana": {"enabled": True, "kind": "solana", "dexscreener": "solana"},
        "elysium": {"enabled": True, "kind": "evm", "dexscreener": "elysium", "rpc_default": "x"},
    },
    "clans": {"alpha": ["A1", "A2", "A3"], "beta": ["B1"], "ely": [W1, W2, W3]},
    "signal": {"window_minutes": 60, "min_wallets_same_clan": 3, "min_clans": 2,
               "min_total_wallets": 3, "cooldown_hours": 24, "ignore_symbols": ["WHYPE"]},
    "safety": {"min_liquidity_usd": 20000},
    "costs": {"fee_pct": 0.5, "slippage_pct": 2.0},
    "measure": {"horizons_hours": [1, 24], "min_alerts_before_verdict": 1},
    "helius": {"base_url": "x", "tx_per_wallet": 50},
    "quote_mints": ["So11111111111111111111111111111111111111112"],
    "ignore_mints": [],
    "discover": {"use_discovered_groups": False},
}


def sol_buy(wallet, mint, ts, n):
    return {"signature": f"{wallet}-{n}", "timestamp": ts, "type": "SWAP",
            "tokenTransfers": [{"toUserAccount": wallet, "mint": mint, "tokenAmount": 5}],
            "nativeTransfers": [{"fromUserAccount": wallet, "amount": 10**8}]}


class FakeEvm:
    """Elysium with blocks of 1 s; holds receipts for buys we inject."""
    def __init__(self, t0):
        self.t0, self.h, self.rc = t0, 1000, {}

    def head(self):
        return self.h

    def block_ts(self, n):
        return self.t0 + n

    def add_buy(self, wallet, token, blk, n):
        txh = f"0x{n:064x}"
        self.rc[txh] = {"blk": blk, "wallet": wallet, "status": "0x1", "from": wallet,
                        "logs": [{"address": token, "topics": [evm.TRANSFER, evm.pad(POOL), evm.pad(wallet)],
                                  "data": "0x10"}]}

    def logs(self, frm, to, topics, address=None):
        want = {evm.unpad(t) for t in topics[2]}
        return [{"transactionHash": h, "blockNumber": hex(r["blk"]), "topics": r["logs"][0]["topics"]}
                for h, r in self.rc.items() if frm <= r["blk"] <= to and r["wallet"] in want]

    def receipt(self, txh):
        return self.rc[txh]


def test_full_multichain_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "STATE_F", tmp_path / "state.json")
    monkeypatch.setattr(main, "ALERTS_F", tmp_path / "alerts.json")
    monkeypatch.setenv("HELIUS_API_KEY", "fake")
    sent = []
    monkeypatch.setattr(telegram, "send", lambda t: sent.append(t) or True)
    monkeypatch.setattr(solana, "mint_authorities", lambda k, m: {"mint_authority": None, "freeze_authority": None})
    monkeypatch.setattr(main.safety, "goplus_token", lambda *a: None)

    t0 = 1_000_000
    txs = {w: [sol_buy(w, "OLDCOIN", 100, 0)] for w in ["A1", "A2", "A3", "B1"]}
    monkeypatch.setattr(solana, "fetch_wallet_txs", lambda base, key, w, lim: list(txs[w]))
    price = {"MEME": 0.001, "RUG": 0.5, EMEME: 2.0}
    sells = {"MEME": 50, "RUG": 0, EMEME: 40}

    def fake_pairs(ch, toks):
        out = {}
        for t in toks:
            k = t.lower() if t.startswith("0x") else t
            if k in price:
                out[k] = {"price_usd": price[k], "liquidity_usd": 50000, "fdv": 1e6, "symbol": k[:6].upper(),
                          "name": k, "pair_created_at": (t0 - 86400) * 1000, "price_change": {"h1": 10},
                          "buys_h1": 40, "sells_h1": sells[k], "buys_h6": 100, "sells_h6": sells[k] * 2,
                          "url": f"https://dexscreener.com/{ch}/{k}"}
        return out
    monkeypatch.setattr(prices, "best_pairs", fake_pairs)
    ely = FakeEvm(t0 - 1000)
    clients = {"elysium": ely}

    # Round 1: warm-up on both chains – no alerts
    s = main.poll(CFG, now=t0, clients=clients)
    assert s["new_buys"] == 0 and sent == []

    # Round 2: 3 alpha wallets buy MEME (Solana) + 3 Elysium wallets buy EMEME + 3 alpha buy RUG (honeypot)
    for i, w in enumerate(["A1", "A2", "A3"]):
        txs[w].insert(0, sol_buy(w, "MEME", t0 + 60 + i * 300, 1))
        txs[w].insert(0, sol_buy(w, "RUG", t0 + 70 + i * 300, 2))
    ely.h = 2500
    for i, w in enumerate([W1, W2, W3]):
        ely.add_buy(w, EMEME, 2000 + i * 100, i)
    s = main.poll(CFG, now=t0 + 1500, clients=clients)
    assert s["alerts_sent"] == 2 and s["blocked"] == 1
    texts = "\n".join(sent)
    assert "på SOLANA" in texts and "på ELYSIUM" in texts and "🟢" in texts
    assert "RUG" not in texts                       # honeypot never reached Telegram

    # Scoring: MEME doubles, EMEME halves, RUG pair disappears
    price["MEME"] = 0.002
    price[EMEME] = 1.0
    del price["RUG"]
    s = main.poll(CFG, now=t0 + 1500 + 3600, clients=clients)
    assert s["results_scored"] == 3
    al = {a["symbol"]: a for a in main.load_json(main.ALERTS_F, [])}
    assert al["MEME"]["results"]["1"]["net"] > 0.85
    assert al[EMEME[:6].upper()]["results"]["1"]["net"] < -0.5
    assert al["RUG"]["safety"] == "red" and al["RUG"]["results"]["1"]["net"] == -1.0

    text = main.report(CFG, now=t0 + 1500 + 3600)
    assert "stoppet av scam-filteret" in text and "Per kjede" in text and "filteret ser ut til å treffe" in text
    print(text)
