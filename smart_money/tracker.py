"""Alert log outcomes: did each breakout alert hit Target 1, Target 2, the stop, or is it still open?

Uses end-of-day highs and lows after the alert day (NSE bhavcopy cache, or
Upstox daily candles if a token is available). If the stop and a target were
both inside one day's range, the stop is assumed first (conservative).
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from .alerts import LOG_FIELDS

log = logging.getLogger(__name__)


def update_outcomes(settings, panel: pd.DataFrame | None = None, max_hold: int | None = None) -> pd.DataFrame | None:
    path = settings.data_dir / "alerts_log.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path, dtype={"outcome": str})
    for c in LOG_FIELDS:
        if c not in df:
            df[c] = np.nan
    for c in ("outcome", "outcome_date", "outcome_price", "r_multiple", "max_up_pct", "max_down_pct", "days_open"):
        df[c] = df[c].astype(object)
    if panel is None:
        from .data import load_price_panel
        panel = load_price_panel(settings)
    if panel is None or panel.empty:
        log.warning("No end-of-day data to update alert outcomes")
        return df
    max_hold = max_hold or int(settings["backtest"]["max_hold_days"])
    panel = panel[panel["series"] == "EQ"] if "series" in panel else panel
    by_sym = {s: g.sort_values("date") for s, g in panel.groupby("symbol")}
    for i, a in df.iterrows():
        if a["type"] != "BREAKOUT" or str(a.get("plan_allowed")) != "True":
            continue
        if str(a.get("outcome")) not in ("OPEN", "nan", ""):
            continue
        g = by_sym.get(a["symbol"])
        if g is None:
            continue
        d0 = pd.Timestamp(a["date"])
        after = g[g["date"] > d0]
        same = g[g["date"] == d0]
        entry, stop, t1, t2 = (float(a[k]) for k in ("entry", "stop", "t1", "t2"))
        risk = entry - stop
        bars = pd.concat([same.assign(same_day=True), after.assign(same_day=False)])
        outcome, odate, opx = "OPEN", "", ""
        hi_seen, lo_seen, n = entry, entry, 0
        for b in bars.itertuples():
            n += 0 if b.same_day else 1
            hi_seen, lo_seen = max(hi_seen, b.high), min(lo_seen, b.low)
            if b.low <= stop:
                outcome, odate, opx = "STOP", b.date, stop
                break
            if not b.same_day and b.high >= t2:
                outcome, odate, opx = "T2", b.date, t2
                break
            if not b.same_day and b.high >= t1 and outcome == "OPEN":
                outcome, odate, opx = "T1", b.date, t1
                break
            if n >= max_hold:
                outcome, odate, opx = "EXPIRED", b.date, b.close
                break
        df.at[i, "outcome"] = outcome
        df.at[i, "outcome_date"] = "" if odate == "" else pd.Timestamp(odate).date().isoformat()
        df.at[i, "outcome_price"] = opx
        df.at[i, "r_multiple"] = round((float(opx) - entry) / risk, 2) if opx != "" and risk > 0 else ""
        df.at[i, "max_up_pct"] = round((hi_seen / entry - 1) * 100, 2)
        df.at[i, "max_down_pct"] = round((lo_seen / entry - 1) * 100, 2)
        df.at[i, "days_open"] = n
    df[LOG_FIELDS].to_csv(path, index=False)
    return df


def summary(df: pd.DataFrame | None) -> str:
    if df is None or df.empty:
        return "No alerts logged yet."
    b = df[(df["type"] == "BREAKOUT") & (df["plan_allowed"].astype(str) == "True")]
    if b.empty:
        return f"{len(df)} alerts logged, none were breakout alerts with a trade plan yet."
    closed = b[b["outcome"].isin(["T1", "T2", "STOP", "EXPIRED"])]
    lines = [f"Breakout alerts with a plan: {len(b)} (closed {len(closed)}, open {int((b['outcome'] == 'OPEN').sum())})"]
    if len(closed):
        r = pd.to_numeric(closed["r_multiple"], errors="coerce")
        wins = (r > 0).mean() * 100
        lines.append(f"Closed: win rate {wins:.0f}%, average {r.mean():+.2f}R, "
                     f"targets {closed['outcome'].isin(['T1', 'T2']).sum()}, stops {(closed['outcome'] == 'STOP').sum()}, "
                     f"expired {(closed['outcome'] == 'EXPIRED').sum()}")
    return "\n".join(lines)
