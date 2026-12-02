import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main
from radar import evm, prices, telegram

POOL = "0x" + "9" * 40
A, B, C, BOT = ("0x" + ch * 40 for ch in "abcf")
S = ["0x" + f"{i:040x}" for i in range(1, 6)]


def test_discover_builds_groups_and_radar_uses_them(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "GROUPS_F", tmp_path / "groups.json")
    monkeypatch.setattr(telegram, "send", lambda t: True)
    cfg = {
        "chains": {"elysium": {"enabled": True, "kind": "evm", "dexscreener": "elysium", "rpc_default": "x"}},
        "clans": {},
        "discover": {"use_discovered_groups": True, "auto_seeds": False,
                     "seed_tokens": [f"elysium:{s}" for s in S], "min_hits": 2, "min_common": 2,
                     "min_group": 3, "first_n_buyers": 50, "evm_window_blocks": 100},
    }
    monkeypatch.setattr(prices, "best_pairs", lambda ch, toks: {t.lower(): {"pair_created_at": 1_000_000} for t in toks})
    # the same three wallets are early in s1..s3; a bot is early everywhere; strangers elsewhere
    early = {S[0]: [A, B, C, BOT], S[1]: [B, A, C, BOT], S[2]: [C, A, BOT],
             S[3]: [BOT, "0x" + "1" * 40], S[4]: [BOT, "0x" + "2" * 40]}
    monkeypatch.setattr(evm, "early_transfers",
                        lambda client, tok, ts, win: [(POOL, w) for w in early[tok]] + [(POOL, "0x" + "3" * 40)] * 0)

    res = main.run_discover(cfg, clients={"elysium": object()})
    assert len(res["groups"]) == 1
    g = res["groups"][0]
    assert g["name"] == "gruppe-elysium-1" and set(g["wallets"]) == {A, B, C}

    wm = main.wallet_clans(cfg)
    assert set(wm) == {A, B, C} and wm[A] == ["gruppe-elysium-1"]
