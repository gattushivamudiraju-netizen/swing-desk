"""Pullback buy rules (version 2, Dec 2026): buy a strong stock when it dips to its 20-day average.

Why these rules: the original breakout rules lost money on real 2026 data (about -0.2R
per trade, mostly stopped out the day after a breakout). These rules were designed on
Feb-Aug 2026 only and then checked on Sep-Dec 2026, which they had never seen.

Setup (checked after the close, all with data up to that day):
  * the stock closed above its prior 50-day high at least once in the last 20 sessions
  * it is above its 50-day average, and that average is higher than 10 sessions ago
  * it did better than the Nifty over the last 60 sessions
  * today's low came within 1% of the 20-day average (EMA20), and it closed no more than 2% below it
  * the market is RISK-ON (Nifty above its 50-day average and at least half of stocks above theirs)
Next session:
  * buy only if the price goes above today's high + 0.2% (the trigger)
  * skip it if it opens more than 0.5 ATR above the trigger (no chasing)
  * stop-loss = entry - 2 ATR (skipped if that is more than 8% away)
  * target = entry + 3 x risk, sold in full; otherwise out at the close after 20 sessions
Costs of 0.25% round trip are taken off every trade.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

RULES = {
    "breakout_within": 20, "sma50_rising_days": 10, "touch_pct": 1.0, "close_below_ema_pct": 2.0,
    "buffer_pct": 0.2, "chase_atr": 0.5, "stop_atr": 2.0, "target_r": 3.0, "max_stop_pct": 8.0,
    "max_hold": 20, "cost_pct": 0.25,
}
DESIGNED_UNTIL = "2026-08-31"   # rules were chosen on data up to this day; later days are an untouched test
NAME = "Pullback buy (rules v2)"


def add_columns(feat: pd.DataFrame) -> pd.DataFrame:
    """Add the point-in-time columns the setup needs. feat is sorted by symbol, date."""
    g = feat.groupby("symbol", sort=False)
    w, k = RULES["breakout_within"], RULES["sma50_rising_days"]
    feat = feat.copy()
    feat["pb_recent_breakout"] = g["breakout"].transform(
        lambda s: s.astype(float).rolling(w, min_periods=1).max()) > 0
    feat["pb_sma50_rising"] = feat["sma50"] > g["sma50"].shift(k)
    return feat


def setup_mask(df: pd.DataFrame, regime_label) -> pd.Series:
    """regime_label: a Series aligned with df (per-row regime) or a single label for all rows."""
    touch = 1 + RULES["touch_pct"] / 100
    floor = 1 - RULES["close_below_ema_pct"] / 100
    m = (df["pb_recent_breakout"].astype(bool) & df["pb_sma50_rising"].astype(bool) & (df["close"] > df["sma50"]) &
         (df["low"] <= df["ema20"] * touch) & (df["close"] >= df["ema20"] * floor) &
         (df["rs60"] > 0) & df["atr14"].notna() & (df["atr14"] > 0))
    return m.fillna(False) & (pd.Series(regime_label, index=df.index) == "RISK-ON")


def plan(high: float, atr: float, close: float | None = None) -> dict:
    trig = high * (1 + RULES["buffer_pct"] / 100)
    stop = trig - RULES["stop_atr"] * atr
    risk = trig - stop
    t1 = trig + RULES["target_r"] * risk
    out = {"trigger": round(trig, 2), "stop": round(stop, 2), "t1": round(t1, 2), "t2": round(t1, 2),
           "chase_max": round(trig + RULES["chase_atr"] * atr, 2), "risk_pct": round(risk / trig * 100, 2),
           "rr": RULES["target_r"]}
    out["ok"] = out["risk_pct"] <= RULES["max_stop_pct"]
    return out


def simulate(feat: pd.DataFrame, regime: pd.DataFrame, start=None, end=None) -> pd.DataFrame:
    """Walk-forward paper trades. feat must have add_columns() applied."""
    reg = feat["date"].map(regime["regime"]) if regime is not None else pd.Series("UNKNOWN", index=feat.index)
    sig = feat[setup_mask(feat, reg)]
    if start:
        sig = sig[sig["date"] >= pd.Timestamp(start)]
    if end:
        sig = sig[sig["date"] <= pd.Timestamp(end)]
    cost = RULES["cost_pct"] / 100
    hold = int(RULES["max_hold"])
    arrays = {}
    for s, d in feat.groupby("symbol", sort=False):
        d = d.reset_index(drop=True)
        arrays[s] = (d["date"].values, d["open"].values, d["high"].values, d["low"].values, d["close"].values,
                     {pd.Timestamp(x): i for i, x in enumerate(d["date"].values)})
    busy, out = {}, []
    for r in sig.sort_values("date").itertuples():
        s, d = r.symbol, r.date
        if s in busy and d <= busy[s]:
            continue
        dates, o, h, lo, c, idx = arrays[s]
        i = idx[pd.Timestamp(d)]
        j = i + 1
        if j >= len(c):
            continue
        p = plan(h[i], r.atr14)
        if h[j] < p["trigger"] or o[j] > p["chase_max"]:
            continue
        e = max(o[j], p["trigger"])
        stop = e - RULES["stop_atr"] * r.atr14
        risk = e - stop
        if risk / e * 100 > RULES["max_stop_pct"]:
            continue
        t1 = e + RULES["target_r"] * risk
        px = why = None
        last = min(j + hold, len(c)) - 1
        k = j
        for k in range(j, last + 1):
            if k == j:                       # entry day: we can't tell the order inside the day, so stop counts first
                if lo[k] <= stop:
                    px, why = stop, "STOP"
                    break
                if c[k] >= t1:
                    px, why = t1, "T1"
                    break
                continue
            if lo[k] <= stop:
                px, why = min(o[k], stop), "STOP"
                break
            if h[k] >= t1:
                px, why = max(o[k], t1), "T1"
                break
        if why is None:
            k = last
            px = c[last]
            why = "OPEN (data ends)" if last == len(c) - 1 and last - j + 1 < hold else "EXPIRED"
        busy[s] = dates[k]
        out.append({"symbol": s, "signal_date": pd.Timestamp(d).date(), "entry_date": pd.Timestamp(dates[j]).date(),
                    "entry": round(e, 2), "stop": round(stop, 2), "t1": round(t1, 2),
                    "exit_date": pd.Timestamp(dates[k]).date(), "exit": round(float(px), 2), "outcome": why,
                    "r": round((px - e - cost * e) / risk, 3), "ret_pct": round((px / e - 1 - cost) * 100, 2),
                    "days": k - j + 1, "score": getattr(r, "score", np.nan), "verdict": getattr(r, "verdict", None),
                    "rvol": round(r.rvol, 2) if pd.notna(r.rvol) else None, "deliv_pct": getattr(r, "deliv_pct", None),
                    "regime": reg.get(r.Index, "UNKNOWN"), "rr_planned": RULES["target_r"]})
    return pd.DataFrame(out)
