import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar import evm
from radar.discover import cluster
from radar.safety import assess
from radar.solana import receivers_excluding_distributors

W = "0x" + "a" * 40
OTHER = "0x" + "b" * 40
POOL = "0x" + "c" * 40
MEME = "0x" + "d" * 40
WHYPE = "0x" + "e" * 40
ENTRY = "0x" + "f" * 40


def tlog(token, frm, to, amount=10):
    return {"address": token, "topics": [evm.TRANSFER, evm.pad(frm), evm.pad(to)], "data": hex(amount)}


# ---------- EVM buy detection ----------
def test_evm_eoa_buy():
    rc = {"from": W, "logs": [tlog(WHYPE, W, POOL), tlog(MEME, POOL, W)]}
    assert evm.buys_from_receipt(rc, W, set()) == [MEME]


def test_evm_smart_account_buy_via_userop_native_payment():
    # Fomo-style smart wallet: tx sent by a bundler, payment in native HYPE (no token log from wallet)
    userop = {"address": ENTRY, "topics": [evm.USEROP, "0x" + "1" * 64, evm.pad(W), evm.pad(evm.ZERO)], "data": "0x"}
    rc = {"from": OTHER, "logs": [userop, tlog(MEME, POOL, W)]}
    assert evm.buys_from_receipt(rc, W, set()) == [MEME]


def test_evm_airdrop_ignored():
    rc = {"from": OTHER, "logs": [tlog(MEME, OTHER, W)]}
    assert evm.buys_from_receipt(rc, W, set()) == []


def test_evm_sell_gives_quote_not_a_meme_buy():
    rc = {"from": W, "logs": [tlog(MEME, W, POOL), tlog(WHYPE, POOL, W)]}
    # WHYPE shows up as "received"; it is filtered later by ignore_symbols at alert time,
    # or here by the ignore set:
    assert evm.buys_from_receipt(rc, W, {WHYPE}) == []


def test_evm_launchpad_mint_on_buy_counts():
    rc = {"from": W, "logs": [tlog(MEME, evm.ZERO, W)]}
    assert evm.buys_from_receipt(rc, W, set()) == [MEME]


def test_pad_unpad():
    assert evm.unpad(evm.pad(W.upper().replace("X", "x"))) == W


# ---------- scam filter ----------
NOW = 1_800_000_000
GOOD = {"liquidity_usd": 80000, "fdv": 1_000_000, "buys_h1": 40, "sells_h1": 30, "buys_h6": 200,
        "sells_h6": 150, "pair_created_at": (NOW - 3 * 3600) * 1000, "price_change": {"h1": 20}}
CFG = {"min_liquidity_usd": 20000, "min_liq_to_fdv": 0.02, "young_minutes": 15, "pumped_h1_pct": 300}


def test_safety_green_solana():
    lvl, why = assess(GOOD, NOW, CFG, solana_auth={"mint_authority": None, "freeze_authority": None})
    assert lvl == "green" and why == []


def test_safety_honeypot_red():
    lvl, why = assess({**GOOD, "sells_h1": 0, "sells_h6": 0}, NOW, CFG, solana_auth={})
    assert lvl == "red" and any("honeypot" in w for w in why)


def test_safety_freeze_authority_red_mint_authority_yellow():
    assert assess(GOOD, NOW, CFG, {"freeze_authority": "X"})[0] == "red"
    lvl, why = assess(GOOD, NOW, CFG, {"mint_authority": "X"})
    assert lvl == "yellow" and "mint" in why[0]


def test_safety_evm_without_goplus_is_yellow_not_green():
    lvl, why = assess(GOOD, NOW, CFG)
    assert lvl == "yellow" and "ikke sikkerhetssjekket" in why[0]


def test_safety_goplus_tax_and_low_liquidity():
    lvl, why = assess({**GOOD, "liquidity_usd": 5000}, NOW, CFG,
                      goplus={"sell_tax": "0.25", "buy_tax": "0", "is_open_source": "1"})
    assert lvl == "red"
    assert any("likviditet bare" in w for w in why) and any("skatt" in w for w in why)


def test_safety_young_and_pumped_yellow():
    info = {**GOOD, "pair_created_at": (NOW - 300) * 1000, "price_change": {"h1": 900}}
    lvl, why = assess(info, NOW, CFG, solana_auth={})
    assert lvl == "yellow" and len(why) == 2


# ---------- early buyers / clustering ----------
def test_receivers_exclude_pools_and_routers():
    tr = [(POOL, "w1"), (POOL, "w2"), ("w1", "w3"), (POOL, "w3"), (POOL, "w1"), ("0x" + "0" * 40, POOL)]
    assert receivers_excluding_distributors(tr) == ["w1", "w2", "w3"]


def test_cluster_finds_group_and_drops_bots():
    early = {
        "s1": ["a", "b", "c", "bot", "x1"],
        "s2": ["b", "a", "c", "bot", "x2"],
        "s3": ["c", "a", "bot", "x3"],
        "s4": ["bot", "y1"],
        "s5": ["bot", "y2", "b"],
    }
    res = cluster(early, min_hits=2, min_common=2, min_group=3, max_share=0.6)
    assert len(res["groups"]) == 1
    g = res["groups"][0]
    assert set(g["wallets"]) == {"a", "b", "c"} and "bot" not in g["wallets"]
    assert set(g["seeds"]) >= {"s1", "s2", "s3"}


def test_cluster_requires_shared_seeds():
    early = {"s1": ["a", "b"], "s2": ["c", "d"], "s3": ["a", "c"]}
    assert cluster(early, min_hits=2, min_common=2, min_group=2)["groups"] == []
