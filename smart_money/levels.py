"""Entry, stop-loss, targets, reward:risk and position size.

Rules (all mechanical, so nothing is invented):
* Trigger / entry = resistance (prior 50-day high) + small buffer. For a stock that
  already broke out today, entry zone = today's close up to trigger + 0.5 ATR.
* Stop = the higher of (10-day low) and (entry - 2 ATR), never more than
  `max_stop_pct` below entry (wider = plan rejected).
* Target 1 = next overhead resistance (52-week high) if it is above entry,
  else entry + 2R ("no overhead resistance in the data"). Target 2 = the larger
  of entry + 3R and a measured move (base height added to the breakout).
* Reward:risk is measured to Target 1. Plans below `min_reward_risk` are rejected.
* Quantity = (capital x risk%) / (entry - stop), capped at max_position_pct of capital.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def plan_for_row(r: pd.Series, general: dict, scan: dict, buffer_pct: float = 0.2) -> dict:
    out = {"plan_ok": False, "plan_note": ""}
    res, atr, close = r.get("resistance"), r.get("atr14"), r.get("close")
    if any(pd.isna(v) for v in (res, atr, close)) or atr <= 0:
        out["plan_note"] = "DATA UNAVAILABLE (not enough history for levels)"
        return out
    broke_out = bool(r.get("breakout"))
    trigger = res * (1 + buffer_pct / 100)
    if broke_out:
        entry = close
        zone_hi = max(trigger, close) + 0.5 * atr
        zone = (round(min(close, trigger), 2), round(zone_hi, 2))
        if close > trigger + float(scan.get("max_chase_atr_eod", 1.5)) * atr:
            out["plan_note"] = f"Closed more than {scan.get('max_chase_atr_eod', 1.5)} ATR above the breakout level - wait for a retest"
    else:
        entry = trigger
        zone = (round(trigger, 2), round(trigger + 0.5 * atr, 2))
    low10 = r.get("low10")
    stop = entry - 2 * atr
    if pd.notna(low10) and low10 < entry:
        stop = max(stop, low10 * 0.995)
    risk = entry - stop
    max_stop = float(scan.get("max_stop_pct", 8.0))
    risk_pct = risk / entry * 100
    hi250 = r.get("high250")
    if pd.notna(hi250) and hi250 > entry * 1.01:
        t1, t1_src = hi250, "52-week high (next overhead resistance)"
    else:
        t1, t1_src = entry + 2 * risk, "2R (no overhead resistance in the data)"
    base_low = r.get("low20")
    measured = entry + (res - base_low) if pd.notna(base_low) else np.nan
    t2 = max(entry + 3 * risk, measured if pd.notna(measured) else 0)
    if t2 <= t1:
        t2 = t1 + risk
    rr = (t1 - entry) / risk if risk > 0 else np.nan
    capital = float(general["capital"])
    risk_amt = capital * float(general["risk_per_trade_pct"]) / 100
    qty = math.floor(risk_amt / risk) if risk > 0 else 0
    cap_qty = math.floor(capital * float(general["max_position_pct"]) / 100 / entry)
    qty = max(0, min(qty, cap_qty))
    out.update({
        "trigger": round(trigger, 2), "entry": round(entry, 2), "entry_zone": zone,
        "stop": round(stop, 2), "risk_pct": round(risk_pct, 2), "t1": round(t1, 2), "t1_source": t1_src,
        "t2": round(t2, 2), "rr": round(rr, 2) if pd.notna(rr) else np.nan, "qty": qty,
        "position_value": round(qty * entry, 0), "risk_amount": round(qty * risk, 0),
        "support": round(float(low10), 2) if pd.notna(low10) else np.nan,
    })
    if risk_pct > max_stop:
        out["plan_note"] = f"Stop {risk_pct:.1f}% away is wider than {max_stop:g}% - skip or wait for a tighter base"
    elif pd.notna(rr) and rr < float(general["min_reward_risk"]):
        out["plan_note"] = f"Reward:risk {rr:.2f} is below 1:{general['min_reward_risk']:g} (overhead resistance too close)"
    elif not out["plan_note"]:
        out["plan_ok"] = True
    return out


def plans(rows: pd.DataFrame, general: dict, scan: dict, buffer_pct: float = 0.2) -> pd.DataFrame:
    recs = [plan_for_row(r, general, scan, buffer_pct) for _, r in rows.iterrows()]
    return pd.DataFrame(recs, index=rows.index)
