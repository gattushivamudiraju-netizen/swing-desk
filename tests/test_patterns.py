import numpy as np
import pandas as pd

from smart_money import patterns
from smart_money.features import add_features


def test_consolidation_breakout_detected():
    n = 80
    close = np.r_[np.linspace(80, 100, 60), np.full(19, 100.0), [106.0]]
    df = pd.DataFrame({"symbol": "AAA", "series": "EQ", "date": pd.bdate_range("2026-01-01", periods=n),
                       "open": close * 0.998, "high": close * 1.01, "low": close * 0.99, "close": close,
                       "volume": np.r_[np.full(n - 1, 1000.0), [3000.0]], "vwap": close, "deliv_qty": 500.0,
                       "deliv_pct": 50.0, "turnover_lacs": 100.0, "industry": "X"})
    f = patterns.add_columns(add_features(df, None, {}))
    last = f.iloc[-1]
    assert last["pat_consolidation_breakout"]
    names = [p["name"] for p in patterns.names_for_row(last)]
    assert "Consolidation breakout" in names
    st = patterns.history_stats(f)
    assert st["consolidation_breakout"]["count"] >= 0 and "_baseline" in st
