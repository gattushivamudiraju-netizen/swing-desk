"""Chart pattern names for each stock and day, from end-of-day prices and volume only.

Every rule looks backwards (data up to that day), so the same columns work for the
evening scan (last day) and for checking how each pattern did in the past.
A stock can show several patterns at once. These are mechanical definitions of the
usual names; a chart reader may draw the lines a little differently.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# key: (name, plain explanation, kind)  kind = "bull", "neutral" or "bear"
PATTERNS: dict[str, tuple[str, str, str]] = {
    "consolidation_breakout": ("Consolidation breakout",
                               "Moved sideways in a tight range (8% or less) for about 2 weeks, then closed above the top of that range on good volume.", "bull"),
    "high52_breakout": ("52-week high breakout", "Closed above its highest price of the past year.", "bull"),
    "range_breakout": ("50-day high breakout", "Closed above its highest price of the last 50 sessions, without a tight range before it.", "bull"),
    "bull_flag": ("Bull flag", "Rose 12% or more in two weeks, then paused for about a week in a small, quiet range near the top.", "bull"),
    "tight_base": ("Tight base below resistance", "Moving in a narrow range (6% or less) just under its 50-day high. A breakout above it would be the next step.", "neutral"),
    "pullback_ema20": ("Pullback to 20-day average", "A stock in an uptrend that dipped to its 20-day average after a recent breakout. This is the setup the trade board buys.", "bull"),
    "pocket_pivot": ("Pocket pivot", "Up day on volume bigger than any down day of the last 10 sessions, above the 50-day average.", "bull"),
    "gap_up": ("Gap up", "Opened above the previous day's high and held it into the close.", "bull"),
    "nr7": ("Narrow-range day (NR7)", "Today's range was the smallest of the last 7 days. A bigger move often follows, in either direction.", "neutral"),
    "inside_day": ("Inside day", "Today's high and low stayed inside yesterday's range, a pause before the next move.", "neutral"),
    "uptrend": ("Higher highs and higher lows", "The last 10 sessions made a higher high and a higher low than the 10 before.", "bull"),
    "churn": ("Churning at resistance", "Heavy volume near the 50-day high with little price progress, which can mean selling into strength.", "bear"),
    "breakdown": ("Breakdown below support", "Closed below its lowest price of the last 20 sessions on above-normal volume.", "bear"),
}
ORDER = list(PATTERNS)


def add_columns(feat: pd.DataFrame) -> pd.DataFrame:
    """Adds one boolean column per pattern (pat_<key>). feat is sorted by symbol, date."""
    df = feat.copy()
    g = df.groupby("symbol", sort=False)
    prev_hi, prev_lo, prev_close = g["high"].shift(1), g["low"].shift(1), g["close"].shift(1)
    base_hi = g["high"].transform(lambda s: s.shift(1).rolling(10, min_periods=10).max())
    base_lo = g["low"].transform(lambda s: s.shift(1).rolling(10, min_periods=10).min())
    base_pct = (base_hi / base_lo - 1) * 100
    rvol = df["rvol"]

    consol = (df["close"] > base_hi) & (base_pct <= 8) & (rvol >= 1.2)
    df["pat_consolidation_breakout"] = consol
    df["pat_high52_breakout"] = (df["close"] > df["high250"]) & (df["n_days"] >= 200)
    df["pat_range_breakout"] = df["breakout"].astype(bool) & ~consol & ~df["pat_high52_breakout"]

    pole = g["close"].shift(5) / g["close"].shift(15) - 1
    hi5 = g["high"].transform(lambda s: s.rolling(5, min_periods=5).max())
    lo5 = g["low"].transform(lambda s: s.rolling(5, min_periods=5).min())
    hi15 = g["high"].transform(lambda s: s.rolling(15, min_periods=15).max())
    vol5 = g["volume"].transform(lambda s: s.rolling(5, min_periods=5).mean())
    df["pat_bull_flag"] = ((pole >= 0.12) & ((hi5 / lo5 - 1) * 100 <= 8) & (df["close"] >= hi15 * 0.9) &
                           (vol5 < df["vol_avg"]))

    hi10 = g["high"].transform(lambda s: s.rolling(10, min_periods=10).max())
    lo10 = g["low"].transform(lambda s: s.rolling(10, min_periods=10).min())
    df["pat_tight_base"] = (((hi10 / lo10 - 1) * 100 <= 6) & df["dist_to_res_pct"].between(0, 3) &
                            ~df["breakout"].astype(bool))

    recent_bo = g["breakout"].transform(lambda s: s.astype(float).rolling(20, min_periods=1).max()) > 0
    sma50_up = df["sma50"] > g["sma50"].shift(10)
    df["pat_pullback_ema20"] = (recent_bo & sma50_up & (df["close"] > df["sma50"]) &
                                (df["low"] <= df["ema20"] * 1.01) & (df["close"] >= df["ema20"] * 0.98))

    dnvol = df["volume"].where(df["down"].astype(bool), 0.0)
    max_dn10 = dnvol.groupby(df["symbol"], sort=False).transform(lambda s: s.shift(1).rolling(10, min_periods=10).max())
    df["pat_pocket_pivot"] = df["up"].astype(bool) & (df["volume"] > max_dn10) & (df["close"] > df["sma50"])

    df["pat_gap_up"] = (df["open"] > prev_hi * 1.005) & (df["close"] > prev_hi)
    rng = df["high"] - df["low"]
    min7 = rng.groupby(df["symbol"], sort=False).transform(lambda s: s.rolling(7, min_periods=7).min())
    df["pat_nr7"] = (rng <= min7) & rng.gt(0)
    df["pat_inside_day"] = (df["high"] < prev_hi) & (df["low"] > prev_lo)
    df["pat_uptrend"] = df["hh"].astype(bool) & df["hl"].astype(bool)
    df["pat_churn"] = df["churn"].astype(bool)
    low20_prev = g["low"].transform(lambda s: s.shift(1).rolling(20, min_periods=20).min())
    df["pat_breakdown"] = (df["close"] < low20_prev) & (rvol >= 1.2)
    for k in ORDER:
        df[f"pat_{k}"] = df[f"pat_{k}"].fillna(False).astype(bool)
    del prev_close
    return df


def names_for_row(r) -> list[dict]:
    out = []
    for k in ORDER:
        v = r.get(f"pat_{k}") if hasattr(r, "get") else getattr(r, f"pat_{k}", False)
        if bool(v) and not (isinstance(v, float) and np.isnan(v)):
            name, why, kind = PATTERNS[k]
            out.append({"key": k, "name": name, "why": why, "kind": kind})
    return out


def history_stats(feat: pd.DataFrame, start=None, hold: int = 10, cost_pct: float = 0.25) -> dict:
    """How each pattern did: buy at the next open, sell at the close `hold` sessions later.
    Compared with doing the same on every stock and day (the baseline)."""
    g = feat.groupby("symbol", sort=False)
    fwd = (g["close"].shift(-hold) / g["open"].shift(-1) - 1) * 100 - cost_pct
    m = fwd.notna()
    if start is not None:
        m &= feat["date"] >= pd.Timestamp(start)
    base = fwd[m]
    out = {"_baseline": {"name": "Any stock, any day", "count": int(len(base)),
                         "avg_pct": round(float(base.mean()), 2) if len(base) else None,
                         "up_pct": round(float((base > 0).mean() * 100), 1) if len(base) else None},
           "_hold_days": hold, "_from": str(pd.Timestamp(start).date()) if start is not None else None}
    for k in ORDER:
        c = f"pat_{k}"
        if c not in feat:
            continue
        x = fwd[m & feat[c]]
        out[k] = {"name": PATTERNS[k][0], "why": PATTERNS[k][1], "kind": PATTERNS[k][2], "count": int(len(x)),
                  "avg_pct": round(float(x.mean()), 2) if len(x) else None,
                  "up_pct": round(float((x > 0).mean() * 100), 1) if len(x) else None}
    return out
