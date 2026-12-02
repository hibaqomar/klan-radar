import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar import research as R

# Real MONTRA Initialize data word layout on Elysium: fee, tickSpacing, hooks, sqrtPrice, tick
MONTRA_INIT_DATA = ("0x" + "0" * 58 + "800000" + "0" * 62 + "c8" + "0" * 24 + "6b1216a40b65c83e9c9e18a562c446697b8cf8ec"
                    + "0" * 22 + "6194acd7f24bfe6381240e" + "f" * 64)


def test_decode_words_from_real_initialize():
    assert R.word(MONTRA_INIT_DATA, 2)[-40:] == "6b1216a40b65c83e9c9e18a562c446697b8cf8ec"   # hooks = launchpad
    assert R.sint(R.word(MONTRA_INIT_DATA, 1), 24) == 200                                  # tick spacing
    assert R.sint(R.word(MONTRA_INIT_DATA, 4), 24) == -1                                    # negative int24


def test_ratio_and_side():
    assert R.ratio(0, 6932, 0) == pytest.approx(2.0, rel=1e-3)        # +6932 ticks ≈ 2x
    assert R.ratio(0, 6932, 1) == pytest.approx(0.5, rel=1e-3)        # token is currency1: inverse


def test_net_costs():
    assert R.net(1.0, 0.5, 2.0) == pytest.approx(0.995 ** 2 * 0.98 / 1.02 - 1)
    assert R.net(0.0, 0.5, 2.0) == -1


def test_signals_k_distinct_within_window():
    buys = [("a", "T", 100), ("a", "T", 105), ("b", "T", 150), ("c", "T", 900), ("x", "T", 120),
            ("a", "U", 100), ("b", "U", 5000)]
    sm = {"a", "b", "c"}
    s2 = R.signals(buys, sm, 2, 200)
    assert s2 == [("T", 150, ["a", "b"])]                                # U: b came too late
    assert R.signals(buys, sm, 3, 1000)[0][:2] == ("T", 900)
    assert len(R.signals(buys, sm, 1, 10)) == 2


def test_pick_smart():
    good = [{"24h": x} for x in (0.5, 0.2, -0.1, 1.5, 0.3)]
    bad = [{"24h": x} for x in (-0.9, -0.5, 3.0, -0.8, -0.6)]
    few = [{"24h": 5.0}]
    assert R.pick_smart({"g": good, "b": bad, "f": few}, 5, 0.4) == ["g"]


def test_rug_block_full_pull_vs_normal_lp_churn():
    def ml(b, delta):
        d = delta if delta >= 0 else (1 << 256) + delta
        return {"blockNumber": hex(b), "logIndex": "0x0", "data": "0x" + "0" * 128 + f"{d:064x}" + "0" * 64}

    class C:
        def __init__(self, logs): self.l = logs
        def logs(self, frm, to, topics, address=None): return [x for x in self.l if frm <= int(x["blockNumber"], 16) <= to]

    pool = {"id": "0x1", "b": 100}
    rug = C([ml(100, 1000), ml(300, -1000)])                       # all launch liquidity pulled (seen live)
    churn = C([ml(100, 1000), ml(150, 500), ml(200, -400), ml(250, -300), ml(260, 200)])   # MONTRA-like
    assert R.rug_block(rug, "pm", pool, 100, 1000) == 300
    assert R.rug_block(churn, "pm", pool, 100, 1000) is None
