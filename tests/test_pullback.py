import numpy as np
import pandas as pd

from smart_money import pullback


def test_plan_levels():
    p = pullback.plan(100.0, 2.0)
    assert p["trigger"] == 100.2
    assert p["stop"] == round(100.2 - 4.0, 2)
    assert p["t1"] == round(100.2 + 3 * 4.0, 2)
    assert p["chase_max"] == 101.2
    assert p["ok"]


def _frame(closes, highs=None, opens=None):
    n = len(closes)
    c = np.array(closes, float)
    h = np.array(highs, float) if highs is not None else c * 1.01
    df = pd.DataFrame({"symbol": "AAA", "date": pd.bdate_range("2026-01-01", periods=n), "open": np.array(opens, float) if opens is not None else c, "high": h,
                       "low": c * 0.99, "close": c, "breakout": True, "sma50": 80 + np.arange(n) * 0.1, "ema20": c,
                       "rs60": 5.0, "atr14": 2.0, "rvol": 1.0, "score": 50.0, "verdict": "NEUTRAL-WATCH",
                       "deliv_pct": 50.0})
    return pullback.add_columns(df)


def test_setup_needs_risk_on():
    df = _frame([100 + i * 0.1 for i in range(30)])
    assert not pullback.setup_mask(df, "CAUTION").any()
    assert pullback.setup_mask(df.iloc[15:], "RISK-ON").any()


def test_simulate_hits_target():
    closes = [100] * 16 + [105, 115, 120, 125]
    opens = [100] * 16 + [101.5, 110, 118, 122]
    highs = [101] * 16 + [106, 116, 121, 126]
    df = _frame(closes, highs, opens)
    reg = pd.DataFrame({"regime": "RISK-ON"}, index=df["date"])
    day = df["date"].iloc[15]
    t = pullback.simulate(df, reg, start=day, end=day)
    assert len(t) == 1
    assert t.iloc[0]["outcome"] == "T1"
    assert t.iloc[0]["r"] > 2.5
