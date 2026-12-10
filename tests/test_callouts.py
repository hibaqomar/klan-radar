from radar.callouts import outcome

def test_outcome_entry_next_bar_and_windows():
    ts = 10_000
    bars = [[9_900, 1, 1, 1, 1, 0]] + [[ts + 300 * k, 2 + k * 0.01, 3 + k * 0.01, 1.5, 2 + k * 0.01, 1] for k in range(300)]
    o = outcome(bars, ts)
    assert o["entry"] == 2          # bar at ts, not the earlier one
    assert abs(o["r1h"] - (2 + 12 * 0.01) / 2) < 1e-9
    assert o["dd24h"] == 0.75

def test_outcome_none_when_no_bar_near_call():
    assert outcome([[0, 1, 1, 1, 1, 0]], 100_000) is None
