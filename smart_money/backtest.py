"""Walk-forward backtest of the score + breakout rules on past end-of-day data.

For each past day, the score is computed only from data up to that day (all
indicators are backward-looking). A signal = a Watchlist C style breakout
(close above the prior 50-day high, RVOL >= 1.5, close in the top 40% of the
day's range, not extended, not trap/distribution). Trades:
  * enter at the NEXT day's open (skipped if it gaps above the entry zone or below the stop)
  * exit at the stop, at Target 1, or after max_hold_days at the close
  * if the stop and target are both inside one day's range, the stop counts first
  * round-trip costs (brokerage, STT, slippage) are subtracted
One open trade per stock at a time. Results are split by score bucket, so you
can see whether a higher score actually meant better trades.

Known limits, stated in the report: today's Nifty 500 list is used for the whole
period (survivorship bias); bulk/block deal and insider history only exist from
the day you started caching them; shareholding/MF/fundamentals are not in history.
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

from . import levels, scoring
from .scanner import compute

log = logging.getLogger(__name__)

BUCKETS = [(0, 40, "score < 40"), (40, 55, "40-55"), (55, 70, "55-70"), (70, 101, "70+")]


def score_history(settings, feat: pd.DataFrame, extras: dict) -> pd.DataFrame:
    subs = scoring.sub_signals(feat)
    subs.update(scoring.institutional_scores_history(feat, extras.get("deals"), int(settings["scan"]["bulk_deal_days"])))
    sc = scoring.combine(feat, subs, settings.weights)
    out = pd.concat([feat, sc[["score", "score_max_available"] + [c for c in sc if c.startswith("pts_")]]], axis=1)
    # point-in-time flags only (no current ASM/band/pledge/events snapshots in the past)
    out["red_flags"] = scoring.red_flags(out, {}, settings["scan"], None)
    out["verdict"] = scoring.verdict(out["score"], out["red_flags"], settings["scan"])
    return out


def simulate(settings, hist: pd.DataFrame, regime: pd.DataFrame, start=None, end=None) -> pd.DataFrame:
    scfg, gcfg, bcfg = settings["scan"], settings["general"], settings["backtest"]
    max_hold = int(bcfg["max_hold_days"])
    cost = float(bcfg["cost_pct_round_trip"]) / 100
    h = hist
    if start:
        h = h[h["date"] >= pd.Timestamp(start)]
    if end:
        h = h[h["date"] <= pd.Timestamp(end)]
    ok = ~h["verdict"].isin(["OPERATOR TRAP", "DISTRIBUTION"])
    sig = h[h["breakout"] & (h["rvol"] >= 1.5) & (h["clv"] >= 0.6) & ok &
            ~(h["ext_above_sma20_pct"] > float(scfg["extended_above_sma20_pct"])) &
            h["resistance"].notna() & h["atr14"].notna()]
    by_sym = {s: g.reset_index(drop=True) for s, g in hist.groupby("symbol")}
    trades, busy_until = [], {}
    buf = float(settings["live"]["breakout_buffer_pct"])
    for r in sig.sort_values("date").itertuples(index=False):
        rs = pd.Series(r._asdict())
        sym, d = rs["symbol"], rs["date"]
        if busy_until.get(sym) is not None and d <= busy_until[sym]:
            continue
        p = levels.plan_for_row(rs, gcfg, scfg, buf)
        if not p.get("plan_ok"):
            continue
        g = by_sym[sym]
        i = g.index[g["date"] == d]
        if len(i) == 0 or i[0] + 1 >= len(g):
            continue
        j = i[0] + 1
        o = g.at[j, "open"]
        stop, t1 = p["stop"], p["t1"]
        if o > p["entry_zone"][1] or o <= stop:
            continue
        entry, risk = o, o - stop
        exit_px, exit_d, why = None, None, None
        for k in range(j, min(j + max_hold, len(g))):
            bo, bh, bl = g.at[k, "open"], g.at[k, "high"], g.at[k, "low"]
            if bl <= stop:
                exit_px, why = (min(bo, stop) if k > j else stop), "STOP"
            elif bh >= t1:
                exit_px, why = (max(bo, t1) if k > j else t1), "T1"
            if why:
                exit_d = g.at[k, "date"]
                break
        if why is None:
            k = min(j + max_hold, len(g)) - 1
            if k - j + 1 < max_hold and k == len(g) - 1:
                why = "OPEN (data ends)"
            else:
                why = "EXPIRED"
            exit_px, exit_d = g.at[k, "close"], g.at[k, "date"]
        r_mult = (exit_px - entry - cost * entry) / risk
        busy_until[sym] = exit_d
        reg = regime["regime"].get(d, "UNKNOWN") if regime is not None else "UNKNOWN"
        trades.append({"symbol": sym, "signal_date": d.date(), "entry_date": g.at[j, "date"].date(),
                       "entry": round(entry, 2), "stop": stop, "t1": t1, "exit_date": exit_d.date(),
                       "exit": round(exit_px, 2), "outcome": why, "r": round(r_mult, 3),
                       "ret_pct": round((exit_px / entry - 1 - cost) * 100, 2), "days": (k - j + 1),
                       "score": rs["score"], "verdict": rs["verdict"], "rvol": round(rs["rvol"], 2),
                       "deliv_pct": rs["deliv_pct"], "regime": reg, "rr_planned": p["rr"]})
    return pd.DataFrame(trades)


def stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"trades": 0}
    closed = t[~t["outcome"].str.startswith("OPEN")]
    r = closed["r"]
    wins, losses = r[r > 0], r[r <= 0]
    eq = r.cumsum()
    dd = (eq - eq.cummax()).min() if len(eq) else 0
    return {
        "trades": len(t), "closed": len(closed),
        "win_rate_pct": round((r > 0).mean() * 100, 1) if len(r) else np.nan,
        "avg_r": round(r.mean(), 3) if len(r) else np.nan,
        "median_r": round(r.median(), 3) if len(r) else np.nan,
        "profit_factor": round(wins.sum() / -losses.sum(), 2) if len(losses) and losses.sum() < 0 else np.nan,
        "stopped_pct": round((closed["outcome"] == "STOP").mean() * 100, 1) if len(closed) else np.nan,
        "target_pct": round((closed["outcome"] == "T1").mean() * 100, 1) if len(closed) else np.nan,
        "expired_pct": round((closed["outcome"] == "EXPIRED").mean() * 100, 1) if len(closed) else np.nan,
        "avg_days": round(closed["days"].mean(), 1) if len(closed) else np.nan,
        "avg_ret_pct": round(closed["ret_pct"].mean(), 2) if len(closed) else np.nan,
        "max_drawdown_r": round(dd, 2),
    }


def run_backtest(settings, start: str | None = None, end: str | None = None) -> dict:
    from .data import load_extras
    t0 = pd.Timestamp.now()
    feat, regime, nifty, info = compute(settings, max_days=None)
    extras = load_extras(settings)
    hist = score_history(settings, feat, extras)
    first_valid = hist.loc[hist["sma50"].notna(), "date"].min()
    if start is None and pd.notna(first_valid):
        start = str((first_valid + pd.Timedelta(days=30)).date())
    trades = simulate(settings, hist, regime, start, end)
    res = {"trades": trades, "overall": stats(trades), "info": info, "start": start,
           "end": end or str(hist["date"].max().date())}
    if not trades.empty:
        res["by_bucket"] = {lab: stats(trades[(trades["score"] >= lo) & (trades["score"] < hi)]) for lo, hi, lab in BUCKETS}
        res["by_regime"] = {k: stats(g) for k, g in trades.groupby("regime")}
        res["plan_min"] = stats(trades[trades["score"] >= float(settings["scan"]["plan_min_score"])])
    # baseline: average forward 10-day return of every stock-day (what "just buying anything" did)
    fwd = hist.groupby("symbol")["close"].shift(-10) / hist.groupby("symbol")["open"].shift(-1) - 1
    mask = (hist["date"] >= pd.Timestamp(start)) if start else slice(None)
    res["baseline_fwd10_pct"] = round(float(fwd[mask].mean() * 100), 2)
    res["seconds"] = (pd.Timestamp.now() - t0).total_seconds()
    res["deals_history_days"] = 0 if extras.get("deals") is None else extras["deals"]["date"].dt.date.nunique()
    res["paths"] = write_backtest(settings, res)
    return res


def write_backtest(settings, res: dict) -> dict:
    folder = Path(settings.reports_dir) / f"backtest_{res['start']}_{res['end']}"
    folder.mkdir(parents=True, exist_ok=True)
    tp = folder / "trades.csv"
    res["trades"].to_csv(tp, index=False)
    L = [f"# Backtest {res['start']} to {res['end']}", "",
         "_Past results on end-of-day data. They do not promise future results._", "",
         f"Universe: {res['info'].get('universe', '')}. Weights scheme: {settings['weights'].get('scheme', 'prompt1')}. "
         f"Entry next day's open, exit at stop / Target 1 / after {settings['backtest']['max_hold_days']} days, "
         f"costs {settings['backtest']['cost_pct_round_trip']}% round trip.", ""]

    def table(title, d):
        L.append(f"## {title}")
        L.append("| Group | Trades | Win % | Avg R | Median R | Profit factor | Stopped % (false signals) | Target % | Expired % | Avg days | Avg return % | Max drawdown (R) |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for k, s in d.items():
            if s.get("trades", 0) == 0:
                L.append(f"| {k} | 0 | | | | | | | | | | |")
                continue
            L.append(f"| {k} | {s['trades']} | {s['win_rate_pct']} | {s['avg_r']} | {s['median_r']} | {s['profit_factor']} | "
                     f"{s['stopped_pct']} | {s['target_pct']} | {s['expired_pct']} | {s['avg_days']} | {s['avg_ret_pct']} | {s['max_drawdown_r']} |")
        L.append("")

    table("All breakout signals", {"all": res["overall"]})
    if "by_bucket" in res:
        table("By Smart Money Score (does a higher score help?)", res["by_bucket"])
        table(f"Score at or above plan threshold ({settings['scan']['plan_min_score']})", {"plan": res["plan_min"]})
        table("By market regime on the signal day", res["by_regime"])
    L.append(f"Baseline: average 10-day return of buying any stock on any day: {res['baseline_fwd10_pct']}%.")
    L.append("")
    L.append("## Limits of this test")
    L.append("- Survivorship bias: today's Nifty 500 members are used for the whole period, so stocks that fell out are missing (results look better than reality).")
    L.append(f"- Bulk/block deal history available for {res['deals_history_days']} days; insider, shareholding, MF and fundamentals are not in the history, so those points are zero in the test.")
    L.append("- End-of-day data: intraday stops and gaps are approximated from daily high/low/open.")
    L.append(f"\n_Took {res['seconds']:.1f} s._")
    mp = folder / "backtest.md"
    mp.write_text("\n".join(L), encoding="utf-8")
    return {"md": mp, "trades": tp}


def _split_stats(t: pd.DataFrame, cut: str) -> dict:
    if t is None or t.empty:
        return {"design": {"trades": 0}, "test": {"trades": 0}}
    d = pd.to_datetime(t["signal_date"])
    test = t[d > pd.Timestamp(cut)]
    return {"design": stats(t[d <= pd.Timestamp(cut)]), "test": stats(test),
            "test_open": int(test["outcome"].astype(str).str.startswith("OPEN").sum()) if len(test) else 0,
            "test_open_avg_r": round(float(test.loc[test["outcome"].astype(str).str.startswith("OPEN"), "r"].mean()), 3)
            if len(test) and test["outcome"].astype(str).str.startswith("OPEN").any() else None}


def run_backtest_v2(settings, start: str | None = None, end: str | None = None) -> dict:
    """Pullback rules (v2) as the main result, with the old breakout rules on the same days for comparison."""
    from . import pullback
    from .data import load_extras
    t0 = pd.Timestamp.now()
    feat, regime, nifty, info = compute(settings, max_days=None)
    extras = load_extras(settings)
    hist = score_history(settings, feat, extras)
    first_valid = hist.loc[hist["sma50"].notna(), "date"].min()
    if start is None and pd.notna(first_valid):
        start = str((first_valid + pd.Timedelta(days=30)).date())
    new = pullback.simulate(hist, regime, start, end)
    old = simulate(settings, hist, regime, start, end)
    cut = pullback.DESIGNED_UNTIL
    res = {"trades": new, "overall": stats(new), "info": info, "start": start,
           "end": end or str(hist["date"].max().date()), "rules": pullback.NAME, "rules_text": pullback.__doc__,
           "designed_until": cut, "split": _split_stats(new, cut),
           "old": {"name": "Breakout rules (v1)", "overall": stats(old), "split": _split_stats(old, cut)}}
    if not new.empty:
        res["by_bucket"] = {lab: stats(new[(new["score"] >= lo) & (new["score"] < hi)]) for lo, hi, lab in BUCKETS}
        res["by_regime"] = {k: stats(g) for k, g in new.groupby("regime")}
    fwd = hist.groupby("symbol")["close"].shift(-10) / hist.groupby("symbol")["open"].shift(-1) - 1
    mask = (hist["date"] >= pd.Timestamp(start)) if start else slice(None)
    res["baseline_fwd10_pct"] = round(float(fwd[mask].mean() * 100), 2)
    res["seconds"] = (pd.Timestamp.now() - t0).total_seconds()
    res["deals_history_days"] = 0 if extras.get("deals") is None else extras["deals"]["date"].dt.date.nunique()
    return res
