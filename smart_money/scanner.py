"""Evening (end-of-day) scan: score every stock, build watchlists A/B/C, write reports."""
from __future__ import annotations

import json
import logging
import numpy as np
import pandas as pd

from . import levels, patterns, pullback, scoring
from .config import Settings
from .data import load_extras, load_fo_panel, load_index_panel, load_price_panel, load_universe
from .features import add_features, add_fo_features, market_regime
from .nse import now_ist

log = logging.getLogger(__name__)


class ScanError(RuntimeError):
    pass


def nifty_series(index_panel: pd.DataFrame) -> pd.Series | None:
    if index_panel is None or index_panel.empty:
        return None
    n = index_panel[index_panel["index"].str.lower() == "nifty 50"]
    if n.empty:
        return None
    return n.drop_duplicates("date").set_index("date")["close"].sort_index()


def prepare_panel(settings: Settings, max_days: int | None = None) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series | None, dict]:
    panel = load_price_panel(settings)
    if panel.empty:
        raise ScanError("No NSE bhavcopy data in the cache. Run: python -m smart_money fetch")
    ucfg = settings["universe"]
    info: dict = {}
    panel = panel[panel["series"].isin(ucfg["allowed_series"])]
    uni = load_universe(settings)
    if ucfg.get("mode", "nifty500") == "nifty500" and uni is not None:
        panel = panel[panel["symbol"].isin(uni["symbol"])]
        info["universe"] = f"Nifty 500 ({panel['symbol'].nunique()} stocks with data)"
    else:
        info["universe"] = f"All EQ-series stocks ({panel['symbol'].nunique()}) before liquidity filter"
        if ucfg.get("mode") == "nifty500":
            info["universe"] += " - Nifty 500 list was unavailable"
    if uni is not None:
        panel = panel.merge(uni[["symbol", "industry", "company"]], on="symbol", how="left")
    else:
        panel["industry"], panel["company"] = np.nan, np.nan
    if max_days:
        dates = np.sort(panel["date"].unique())[-max_days:]
        panel = panel[panel["date"].isin(dates)]
    idx = load_index_panel(settings)
    nifty = nifty_series(idx)
    fo = load_fo_panel(settings)
    return panel, fo, nifty, info


def compute(settings: Settings, max_days: int | None = 320):
    panel, fo, nifty, info = prepare_panel(settings, max_days)
    feat = add_features(panel, nifty, settings["scan"])
    feat = add_fo_features(feat, fo if fo is not None and not fo.empty else None)
    feat = pullback.add_columns(feat)
    feat = patterns.add_columns(feat)
    regime = market_regime(feat, nifty)
    return feat, regime, nifty, info


def score_rows(rows: pd.DataFrame, extras: dict, settings: Settings, as_of: pd.Timestamp):
    scfg = settings["scan"]
    subs = scoring.sub_signals(rows)
    inst_subs, evidence = scoring.institutional_scores(rows, extras, as_of, scfg)
    subs.update(inst_subs)
    scored = scoring.combine(rows, subs, settings.weights)
    out = pd.concat([rows, scored], axis=1)
    out["red_flags"] = scoring.red_flags(out, extras, scfg, as_of)
    out["verdict"] = scoring.verdict(out["score"], out["red_flags"], scfg)
    out["excluded"] = out["red_flags"].map(scoring.is_excluded)
    lv = levels.plans(out, settings["general"], {**scfg, **settings["live"]},
                      float(settings["live"]["breakout_buffer_pct"]))
    out = pd.concat([out, lv], axis=1)
    return out, evidence


def run_scan(settings: Settings, as_of: str | None = None, feat=None, regime=None, info=None) -> dict:
    t0 = pd.Timestamp.now()
    if feat is None:
        feat, regime, _, info = compute(settings)
    extras = load_extras(settings)
    dates = np.sort(feat["date"].unique())
    d = pd.Timestamp(as_of) if as_of else pd.Timestamp(dates[-1])
    if d not in set(pd.to_datetime(dates)):
        raise ScanError(f"No data for {d.date()}. Latest available: {pd.Timestamp(dates[-1]).date()}")
    rows = feat[feat["date"] == d].copy()
    ucfg = settings["universe"]
    liquid = (rows["close"] >= float(ucfg["min_price"])) & (rows["turnover_avg_cr"] >= float(ucfg["min_avg_turnover_cr"]))
    illiquid = rows[~liquid]["symbol"].tolist()
    rows = rows[liquid].copy()
    if rows.empty:
        raise ScanError("No liquid stocks left after filters - check data and universe settings")
    scored, evidence = score_rows(rows, extras, settings, d)
    scfg = settings["scan"]
    plan_min = float(scfg["plan_min_score"])
    scored["plan_allowed"] = scored["plan_ok"] & (scored["score"] >= plan_min) & ~scored["excluded"] & \
        scored["verdict"].isin(["STRONG ACCUMULATION", "EARLY ACCUMULATION"])
    reg = regime.loc[d] if d in regime.index else None
    regime_label = reg["regime"] if reg is not None else "UNKNOWN"
    try:
        nifty_chg = float((regime["nifty"].pct_change() * 100).get(d))
    except (KeyError, TypeError, ValueError):
        nifty_chg = None

    ok = ~scored["excluded"] & ~scored["verdict"].isin(["OPERATOR TRAP", "DISTRIBUTION"])
    not_ext = ~(scored["ext_above_sma20_pct"] > float(scfg["extended_above_sma20_pct"]))
    has_inst = scored["symbol"].map(lambda s: bool(
        (evidence["deals"].get(s) and evidence["deals"][s]["net"] > 0)
        or (evidence["insider"].get(s) or {}).get("promoter_buy")
        or (evidence["shareholding"].get(s) or {}).get("chg", 0) > 0
        or (evidence["mf"].get(s) or {}).get("chg", 0) > 0))
    wl_a = scored[ok & has_inst].sort_values("score", ascending=False)
    wl_b = scored[ok & not_ext & (scored["score"] >= float(scfg["watch_min_score"])) & ~scored["breakout"]
                  & scored["dist_to_res_pct"].between(0, 8)].sort_values("score", ascending=False)
    wl_c = scored[ok & not_ext & scored["breakout"] & (scored["rvol"] >= 1.5) & (scored["clv"] >= 0.6)
                  & scored["plan_ok"]].sort_values("score", ascending=False)

    # pullback buys (rules v2): the setup is checked on all stocks with enough history, liquid ones only
    wl_p = scored[pullback.setup_mask(scored, regime_label)].copy()
    if not wl_p.empty:
        pp = [pullback.plan(r["high"], r["atr14"]) for _, r in wl_p.iterrows()]
        wl_p["pb_plan"] = pp
        wl_p = wl_p[[x["ok"] for x in pp]].sort_values("rs60", ascending=False)
    try:
        first = feat.loc[feat["sma50"].notna(), "date"].min()
        pstats = patterns.history_stats(feat, first + pd.Timedelta(days=30) if pd.notna(first) else None)
    except Exception as exc:  # noqa: BLE001
        log.warning("pattern stats failed: %s", exc)
        pstats = None
    sectors = sector_table(feat, d)
    result = {"pattern_stats": pstats, "feat": feat,
        "as_of": d, "scored": scored, "A": wl_a, "B": wl_b, "C": wl_c, "P": wl_p, "evidence": evidence,
        "regime": reg, "regime_label": regime_label, "nifty_chg_pct": nifty_chg, "sectors": sectors, "illiquid": illiquid,
        "extras": extras, "info": info or {}, "generated_ist": now_ist(),
        "seconds": (pd.Timestamp.now() - t0).total_seconds(),
    }
    from .report import write_reports
    result["paths"] = write_reports(settings, result)
    write_live_watchlist(settings, result)
    return result


def sector_table(feat: pd.DataFrame, d: pd.Timestamp) -> pd.DataFrame:
    rows = feat[(feat["date"] == d) & feat["industry"].notna()]
    if rows.empty or rows["sector_rank"].isna().all():
        return pd.DataFrame()
    t = rows.groupby("industry").agg(rank=("sector_rank", "first"), ret20=("sector_ret20", "first"),
                                     rs_vs_nifty=("sector_rs20", "first"), uptrend=("sector_above_ma", "first"),
                                     stocks=("symbol", "count")).sort_values("rank")
    return t.round(2)


def write_live_watchlist(settings: Settings, result: dict) -> None:
    """The live monitor reads this file. Contains EOD levels; live prices come from Upstox."""
    scored = result["scored"]
    max_n = int(settings["live"]["max_symbols"])
    pick = pd.concat([result["C"], result["B"], result["A"]]).drop_duplicates("symbol")
    pick = pick[pick["score"] >= float(settings["scan"]["watch_min_score"]) - 10].head(max_n)
    items = []
    buf = float(settings["live"]["breakout_buffer_pct"])
    for _, r in pick.iterrows():
        # A stock that already broke out at the close gets its breakout-day high as tomorrow's trigger
        # (continuation), so the live monitor doesn't fire on a level that was crossed yesterday.
        res_live = _num(r.get("resistance"))
        if bool(r.get("breakout")) and pd.notna(r.get("high")):
            res_live = round(max(float(r["resistance"]), float(r["high"])), 2)
        trig_live = round(res_live * (1 + buf / 100), 2) if res_live else None
        items.append({
            "symbol": r["symbol"], "company": None if pd.isna(r.get("company")) else r.get("company"),
            "industry": None if pd.isna(r.get("industry")) else r.get("industry"),
            "score": float(r["score"]), "verdict": r["verdict"], "plan_allowed": bool(r["plan_allowed"]),
            "resistance": res_live, "trigger": trig_live, "eod_breakout": bool(r.get("breakout")),
            "stop": _num(r.get("stop")), "t1": _num(r.get("t1")), "t2": _num(r.get("t2")),
            "atr": _num(r.get("atr14")), "avg_volume": _num(r.get("vol_avg")),
            "eod_close": _num(r.get("close")), "low10": _num(r.get("low10")),
            "high250": _num(r.get("high250")), "low20": _num(r.get("low20")),
            "flags": list(r["red_flags"]), "watchlists": [k for k in "ABC" if r["symbol"] in set(result[k]["symbol"])],
            "reasons": top_reasons(r),
        })
    picked = {x["symbol"] for x in items}
    radar = []
    for _, r in scored[~scored["symbol"].isin(picked) & ~scored["excluded"]].sort_values(
            "turnover_avg_cr", ascending=False).head(int(settings["live"].get("radar_max", 400))).iterrows():
        radar.append({"symbol": r["symbol"], "score": float(r["score"]), "verdict": r["verdict"],
                      "avg_volume": _num(r.get("vol_avg")), "resistance": _num(r.get("resistance")),
                      "atr": _num(r.get("atr14")), "eod_close": _num(r.get("close"))})
    payload = {"eod_date": str(result["as_of"].date()), "generated_ist": result["generated_ist"].isoformat(timespec="seconds"),
               "regime": result["regime_label"], "stocks": items, "radar": radar}
    (settings.data_dir / "watchlist_latest.json").write_text(json.dumps(payload, indent=2, default=str))


def top_reasons(r: pd.Series, n: int = 5) -> list[str]:
    reasons = []
    for name, label in scoring.SIGNAL_LABELS.items():
        v = r.get(f"sig_{name}")
        if v is not None and pd.notna(v) and v >= 0.75:
            reasons.append(label)
    return reasons[:n]


def _num(v):
    return None if v is None or (isinstance(v, float) and np.isnan(v)) or pd.isna(v) else round(float(v), 2)
