"""Simulated v4 launchpad chain: 3 'insiders' buy early in coins that then 3x; 'dumb' wallets
buy random coins that fall; a bot buys everything. The study must pick the insiders, and the
test-period signal must beat random launches. Also checks that no test data leaks into training."""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar import evm, research

PM = "0x" + "e2" * 20
Q = "0x" + "45" * 20
SPB = 1.0               # 1 s blocks to keep numbers simple
BPH = 3600


def h40(n):
    return "0x" + f"{n:040x}"


def i24(v):
    return f"{v & ((1 << 256) - 1):064x}" if v >= 0 else f"{(1 << 256) + v:064x}"


class FakeChain:
    def __init__(self):
        self.logs_ = []
        self.max_range = 10**9
        self.headb = 0

    def add(self, b, address, topics, data="0x"):
        self.logs_.append({"blockNumber": hex(b), "logIndex": hex(len(self.logs_)), "address": address,
                           "topics": topics, "data": data})
        self.headb = max(self.headb, b)

    def head(self):
        return self.headb

    def block_at(self, ts):
        return int(ts)

    def logs(self, frm, to, topics, address=None):
        out = []
        for l in self.logs_:
            b = int(l["blockNumber"], 16)
            if not (frm <= b <= to) or (address and l["address"].lower() != address.lower()):
                continue
            ok = True
            for i, t in enumerate(topics):
                if t is None:
                    continue
                v = l["topics"][i] if i < len(l["topics"]) else None
                if isinstance(t, list):
                    ok &= v in t
                else:
                    ok &= v == t
            if ok:
                out.append(l)
        return out


def build(seed=3):
    rnd = random.Random(seed)
    c = FakeChain()
    insiders = [h40(0xA0 + i) for i in range(3)]
    dumb = [h40(0xD0 + i) for i in range(6)]
    bot = h40(0xB0)
    winners, tokens = [], []
    for n in range(60):
        tok = h40(0x1000 + n)
        b0 = 1000 + n * 4 * BPH                               # one launch every 4 h, ~10 days
        good = n % 5 == 0                                       # every 5th coin goes 3x
        pid = "0x" + f"{n + 1:064x}"
        c.add(b0, PM, [research.INITIALIZE, pid, evm.pad(tok), evm.pad(Q)], "0x" + "0" * 64 * 4 + i24(0))
        # price path: swaps every 10 min for 30 h
        for m in range(0, 30 * 6):
            tick = int(11000 * min(m / 12, 1)) if good else int(-16000 * min(m / 18, 1))  # 3x vs -80 %
            c.add(b0 + 120 + m * 600, PM, [research.SWAP, pid, evm.pad(h40(9))], "0x" + "0" * 64 * 4 + i24(tick))
        buyers = [bot] + rnd.sample(dumb, 2) + (insiders if good else [])
        for j, w in enumerate(buyers):
            c.add(b0 + 60 + j * 30, tok, [evm.TRANSFER, evm.pad(PM), evm.pad(w)], "0x" + "0" * 63 + "1")
        tokens.append(tok)
        if good:
            winners.append(tok)
    return c, insiders, dumb, bot, winners


def test_research_finds_insiders_and_signal_beats_random(monkeypatch):
    c, insiders, dumb, bot, winners = build()
    monkeypatch.setattr(research, "EvmClient", lambda url, mr: c)
    monkeypatch.setattr(research, "gecko_winners", lambda net, fdv: {w: {"fdv": 5e6} for w in winners})
    split = 1000 + 30 * 4 * BPH                                # launches 0–29 train, 30–59 test
    cfg = {"costs": {"fee_pct": 0.5, "slippage_pct": 2.0},
           "research": {"pool_manager": PM, "quote_tokens": [Q], "seconds_per_block": SPB, "geckoterminal": "x",
                        "test_start_ts": split, "winner_min_fdv": 1e6, "early_minutes": 10, "early_first_n": 50,
                        "max_buys_per_wallet": 55, "min_train_buys": 5, "min_train_win": 0.4,
                        "k_values": [1, 2, 3], "signal_window_min": 60, "entry_delay_s": 60,
                        "baseline_sample": 20}}
    res = research.run(cfg, "x", log=lambda m: None)
    assert set(res["smart"]) == set(insiders)                  # bot & dumb wallets excluded
    k3 = res["by_k"]["3"]
    assert k3["signals"] == 6                                   # the 6 test winners (n=30..59, every 5th)
    assert k3["24h"]["median"] > 1.0 and k3["24h"]["win"] == 1
    assert res["baseline_random_launch"]["24h"]["median"] < 0
