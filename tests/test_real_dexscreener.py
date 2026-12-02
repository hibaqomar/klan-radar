"""Real DexScreener responses (fetched 1 Dec 2026), trimmed to the fields the bot reads.
Checks parsing, copycat tokens, missing fields and the scam filter on live Elysium coins."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.prices import pick_best
from radar.safety import assess

LONGCAT = "0xbb5629257e6A28Fe3dbd8f9eB032129FE238d7b6"
MONTRA = "0x063F7Cc5339f92a5FD7BaF3D22233044FdA1F327"
FAKE_MONTRA = "0x470bF7A0749FB3d84Ad8a1Dead9361121f257491"
NOW = 1796083200 + 21 * 3600 + 17 * 60          # 1 Dec 2026 21:17 UTC

TOKENS_V1 = [  # /tokens/v1/elysium/LONGCAT,MONTRA
    {"chainId": "elysium", "baseToken": {"address": LONGCAT, "symbol": "LONGCAT", "name": "LONGCAT"},
     "priceUsd": "0.001322", "liquidity": {"usd": 122429.1}, "fdv": 1305913, "pairCreatedAt": 1796042480000,
     "priceChange": {"h1": 9.03, "h6": -17.63, "h24": 249},
     "txns": {"h1": {"buys": 115, "sells": 67}, "h6": {"buys": 1332, "sells": 1213}},
     "volume": {"h24": 1546066.66},
     "url": "https://dexscreener.com/elysium/0xea5ce625c5dc4d657755d526ca8ef16936ca1ba13d60cfe653c38048631f35f7"},
    {"chainId": "elysium", "baseToken": {"address": MONTRA, "symbol": "MONTRA", "name": "Montra"},
     "priceUsd": "0.03383", "liquidity": {"usd": 1463289.92}, "fdv": 30199383, "pairCreatedAt": 1794271004000,
     "priceChange": {"h1": -0.82, "h6": -15.14, "h24": 16.14},
     "txns": {"h1": {"buys": 275, "sells": 128}, "h6": {"buys": 1926, "sells": 901}},
     "volume": {"h24": 2818079.96},
     "url": "https://dexscreener.com/elysium/0x3e373dfe40db272433dca58527abac38dbd7acb0b6c92090c202a1eac7272a1d"},
]

SEARCH_MONTRA = [  # /latest/dex/search?q=MONTRA (subset): many pools, a missing liquidity, copycats
    {"baseToken": {"address": MONTRA, "symbol": "MONTRA"}, "priceUsd": "0.03759",
     "liquidity": {"usd": 1576039.56}, "fdv": 33597980, "pairCreatedAt": 1794271004000,
     "txns": {"h1": {"buys": 390, "sells": 82}}},
    {"baseToken": {"address": MONTRA, "symbol": "MONTRA"}, "priceUsd": "0.03774",
     "liquidity": {"usd": 221926.67}, "fdv": 33730489, "pairCreatedAt": 1794280938000},
    {"baseToken": {"address": MONTRA, "symbol": "MONTRA"}, "priceUsd": "0.03747",
     "fdv": 33488403, "pairCreatedAt": 1796122992000, "priceChange": {}},          # no 'liquidity'
    {"baseToken": {"address": MONTRA, "symbol": "MONTRA"}, "priceUsd": "0.02969",
     "liquidity": {"usd": 0}, "fdv": 26536246, "pairCreatedAt": 1795750734000},
    {"baseToken": {"address": FAKE_MONTRA, "symbol": "MONTRA"}, "priceUsd": "0.000003586",
     "liquidity": {"usd": 17720.3}, "fdv": 35867, "pairCreatedAt": 1794366919000,
     "txns": {"h1": {"buys": 49, "sells": 19}}},
]

CFG = {"min_liquidity_usd": 20000, "min_liq_to_fdv": 0.02, "young_minutes": 15, "pumped_h1_pct": 300}


def test_tokens_v1_parsing_case_insensitive():
    best = pick_best(TOKENS_V1, {LONGCAT.lower(), MONTRA})       # bot may hold either case
    assert set(best) == {LONGCAT.lower(), MONTRA.lower()}
    lc = best[LONGCAT.lower()]
    assert lc["symbol"] == "LONGCAT" and lc["price_usd"] == 0.001322 and lc["buys_h6"] == 1332
    assert lc["first_pair_created_at"] == 1796042480000


def test_picks_most_liquid_real_pool_and_oldest_launch_ignores_copycat():
    best = pick_best(SEARCH_MONTRA, {MONTRA}, "elysium")
    m = best[MONTRA.lower()]
    assert m["liquidity_usd"] == 1576039.56                      # the real main pool
    assert m["first_pair_created_at"] == 1794271004000           # launch, not a later pool
    assert FAKE_MONTRA.lower() not in best                       # same ticker, different contract


def test_safety_on_real_coins():
    best = pick_best(TOKENS_V1, {LONGCAT, MONTRA}, "elysium")
    lvl_l, why_l = assess(best[LONGCAT.lower()], NOW, CFG)
    lvl_m, why_m = assess(best[MONTRA.lower()], NOW, CFG)
    # Elysium has no GoPlus data -> never green; otherwise both look like real, two-way-traded coins
    assert lvl_l == "yellow" and lvl_m == "yellow"
    assert all("honeypot" not in w for w in why_l + why_m)
    assert any("ikke sikkerhetssjekket" in w for w in why_l)
    print("\nLONGCAT:", lvl_l, why_l, "\nMONTRA:", lvl_m, why_m)


def test_copycat_montra_would_be_flagged():
    fake = pick_best(SEARCH_MONTRA, {FAKE_MONTRA}, "elysium")[FAKE_MONTRA.lower()]
    lvl, why = assess(fake, NOW, CFG)
    assert lvl == "red" and any("likviditet bare" in w for w in why)
