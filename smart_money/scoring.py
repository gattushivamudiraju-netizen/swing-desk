"""Smart Money score (0-100), red flags and verdict.

Each category is built from small sub-signals scored 0..1. A sub-signal whose
data is missing scores 0 (no points for missing or unverified information) and
is reported as DATA UNAVAILABLE. Category points = weight x weighted average of
its sub-signals. Weights come from config (scheme prompt1 by default).
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

CATEGORIES = ["volume", "price_action", "delivery", "institutional", "derivatives",
              "relative_strength", "technical", "sector", "fundamentals"]

INSTITUTION_WORDS = re.compile(
    r"(MUTUAL FUND|\bMF\b|\bFUND\b|FUNDS\b|INSURANCE|ASSURANCE|PENSION|PROVIDENT|ASSET MANAGEMENT|"
    r"\bAMC\b|\bSICAV\b|\bPLC\b|\bETF\b|\bLIC\b|LIFE INSURANCE|INVESTMENT MANAGEMENT|"
    r"\bFPI\b|\bFII\b|SOVEREIGN|GOVERNMENT OF|MONETARY AUTHORITY|ENDOWMENT|\bODI\b|GOLDMAN SACHS|"
    r"MORGAN STANLEY|SOCIETE GENERALE|NOMURA|CITIGROUP|J ?\.? ?P\.? ?MORGAN|BNP PARIBAS|BOFA|MERRILL|\bUBS\b|"
    r"\bCLSA\b|VANGUARD|BLACKROCK|ABU DHABI|NORGES|\bGIC\b|TEMASEK|FIDELITY|INVESCO|ABERDEEN|COPTHALL|"
    r"INTEGRATED CORE|\bPTE\b|INTERNATIONAL OPPORTUNITIES|EMERGING MARKETS|INDIA OPPORTUNITIES)",
    re.I)
PROPRIETARY_WORDS = re.compile(
    r"(BROKING|BROKERS|STOCK ?BROK|SHARE ?BROK|COMMODIT|ARBITRAGE|CAPITAL MARKETS|FINSTOCK|SECURITIES RESEARCH|"
    r"GRAVITON|HRTI|IRAGE|JUNOMONETA|QE SECURITIES|NK SECURITIES|MUSIGMA|SILVERLEAF|ALPHAGREP|TOWER RESEARCH|"
    r"JUMP TRADING|ELIXIR|PACE STOCK|MANSI SHARE|DOVETAIL|ESTEE)",
    re.I)
COMPANY_WORDS = re.compile(r"(\bLTD\b|LIMITED|\bLLP\b|PRIVATE|\bPVT\b|CORPORATION|\bINC\b|TRUST|HOLDINGS|CAPITAL|VENTURES|PARTNERS)", re.I)


def _step(x: pd.Series, levels: list[tuple[float, float]]) -> pd.Series:
    """levels: [(threshold, score), ...] ascending threshold; returns score of highest passed."""
    out = pd.Series(0.0, index=x.index)
    for thr, sc in levels:
        out = np.where(x >= thr, sc, out)
    out = pd.Series(out, index=x.index, dtype=float)
    out[x.isna()] = np.nan
    return out


def _b(cond: pd.Series, avail: pd.Series) -> pd.Series:
    s = cond.astype(float)
    s[~avail] = np.nan
    return s


def sub_signals(f: pd.DataFrame) -> dict[str, dict[str, tuple[float, pd.Series]]]:
    """Return {category: {name: (intra_weight, score_series_or_nan)}} for panel-based data."""
    S: dict[str, dict[str, tuple[float, pd.Series]]] = {c: {} for c in CATEGORIES}
    up_today = f["chg_pct"] > 0

    # Volume & unusual activity
    S["volume"]["rvol"] = (0.45, _step(f["rvol"], [(1.5, 0.4), (2.0, 0.75), (3.0, 1.0)]))
    S["volume"]["up_down_volume"] = (0.30, _step(f["updown_vol_ratio"], [(1.2, 0.5), (1.6, 1.0)]))
    S["volume"]["pocket_pivots"] = (0.25, _step(f["pocket_pivots10"], [(1, 0.6), (2, 1.0)]))

    # Price action & accumulation
    struct = np.where(f["hh"] & f["hl"], 1.0, np.where(f["hl"], 0.5, 0.0))
    S["price_action"]["higher_highs_lows"] = (0.25, pd.Series(struct, index=f.index).where(f["low10"].notna()))
    S["price_action"]["strong_closes"] = (0.25, _step(f["clv5"], [(0.55, 0.5), (0.65, 1.0)]))
    obv = np.where(f["obv_slope20"] > 0, np.where(f["obv_high50"], 1.0, 0.5), 0.0)
    S["price_action"]["obv_rising"] = (0.25, pd.Series(obv, index=f.index).where(f["obv_slope20"].notna()))
    S["price_action"]["ad_line_rising"] = (0.25, _b(f["ad_slope20"] > 0, f["ad_slope20"].notna()))

    # Delivery (NSE security-wise delivery data)
    has_d = f["deliv_pct"].notna() & f["deliv_avg_pct"].notna()
    ratio = f["deliv_pct"] / f["deliv_avg_pct"]
    surge = np.where((ratio >= 1.3) & up_today, 1.0, np.where((ratio >= 1.15) & up_today, 0.5, 0.0))
    S["delivery"]["delivery_surge_vs_avg"] = (0.30, pd.Series(surge, index=f.index).where(has_d))
    lvl = np.where((f["deliv_pct"] >= 50) & (f["chg_pct"] >= 0), 1.0,
                   np.where((f["deliv_pct"] >= 40) & (f["chg_pct"] >= 0), 0.5, 0.0))
    S["delivery"]["delivery_above_50pct"] = (0.25, pd.Series(lvl, index=f.index).where(f["deliv_pct"].notna()))
    S["delivery"]["delivery_qty_trend"] = (0.25, _step(f["deliv_qty5"] / f["deliv_qty20"], [(1.2, 0.5), (1.5, 1.0)]))
    diff = f["deliv_up_avg"] - f["deliv_dn_avg"]
    S["delivery"]["delivery_higher_on_up_days"] = (0.20, _step(diff, [(0.0001, 0.5), (3.0, 1.0)]))

    # Derivatives (only F&O stocks have this)
    fo = f.get("fo_signal")
    if fo is not None:
        sc = pd.Series(np.select([fo == "LONG BUILD-UP", fo == "SHORT COVERING"], [1.0, 0.5], 0.0), index=f.index)
        S["derivatives"]["futures_oi_buildup"] = (1.0, sc.where(fo.notna()))
    else:
        S["derivatives"]["futures_oi_buildup"] = (1.0, pd.Series(np.nan, index=f.index))

    # Relative strength
    S["relative_strength"]["rs_vs_nifty_20d"] = (0.35, _b(f["rs20"] > 0, f["rs20"].notna()))
    S["relative_strength"]["rs_vs_nifty_60d"] = (0.30, _b(f["rs60"] > 0, f["rs60"].notna()))
    S["relative_strength"]["rs_vs_sector_20d"] = (0.35, _b(f["stock_vs_sector20"] > 0, f["stock_vs_sector20"].notna()))

    # Technical structure
    trend = np.where((f["close"] > f["ema20"]) & (f["ema20"] > f["ema50"]), 1.0,
                     np.where(f["close"] > f["ema50"], 0.5, 0.0))
    S["technical"]["ema_trend"] = (0.35, pd.Series(trend, index=f.index).where(f["ema50"].notna()))
    r = f["rsi14"]
    rsi = np.select([(r >= 50) & (r <= 70), (r > 70) & (r <= 75), (r >= 45) & (r < 50)], [1.0, 0.4, 0.3], 0.0)
    S["technical"]["rsi_healthy"] = (0.20, pd.Series(rsi, index=f.index).where(r.notna()))
    S["technical"]["above_vwap"] = (0.15, _b(f["close"] >= f["vwap"], f["vwap"].notna()))
    tight = (f["atr10"] / f["atr50"] < 0.8) | (f["range20_pct"] < 12)
    near = f["dist_to_res_pct"].between(-3, 5)
    base = np.where(tight & near, 1.0, np.where(tight | near, 0.5, 0.0))
    S["technical"]["tight_base_near_resistance"] = (0.20, pd.Series(base, index=f.index).where(f["atr50"].notna()))
    S["technical"]["above_200dma"] = (0.10, _b(f["close"] > f["sma200"], f["sma200"].notna()))

    # Sector strength / rotation
    S["sector"]["sector_uptrend"] = (0.4, f["sector_above_ma"].astype(float))
    third = f["sector_count"] / 3
    rank = np.where(f["sector_rank"] <= third, 1.0, np.where(f["sector_rank"] <= 2 * third, 0.5, 0.0))
    S["sector"]["sector_rotation_rank"] = (0.6, pd.Series(rank, index=f.index).where(f["sector_rank"].notna()))
    return S


# --------------------------------------------------------- event evidence
def classify_client(name: str) -> str:
    n = str(name)
    if PROPRIETARY_WORDS.search(n):
        return "broker/prop desk"
    if INSTITUTION_WORDS.search(n):
        return "fund/insurer/FPI name"
    if COMPANY_WORDS.search(n):
        return "company/other entity"
    return "individual"


def _clean_deals(d: pd.DataFrame) -> pd.DataFrame:
    """Drop prop desks and same-day round trips (a client buying AND selling the stock that day = intraday churn)."""
    d = d.copy()
    d["who"] = d["client"].map(classify_client)
    d = d[d["who"] != "broker/prop desk"]
    d["signed"] = np.where(d["side"].astype(str).str.upper().str.startswith("B"), d["qty"], -d["qty"])
    sides = d.groupby(["date", "symbol", "client"])["signed"].agg(lambda x: (x > 0).any() and (x < 0).any())
    rt = sides[sides].index
    if len(rt):
        d = d.set_index(["date", "symbol", "client"]).drop(index=rt, errors="ignore").reset_index()
    return d


def deal_evidence(deals: pd.DataFrame | None, symbols: list[str], as_of: pd.Timestamp,
                  days: int) -> dict[str, dict]:
    """Net buy/sell from bulk & block deals in the window, per symbol (prop desks and round trips removed)."""
    out: dict[str, dict] = {}
    if deals is None:
        return out
    d = deals[(deals["date"] <= as_of) & (deals["date"] > as_of - pd.Timedelta(days=days))]
    d = d[d["symbol"].isin(symbols)]
    if d.empty:
        return out
    d = _clean_deals(d)
    for sym, part in d.groupby("symbol"):
        inst = part[part["who"] == "fund/insurer/FPI name"]["signed"].sum()
        allnet = part["signed"].sum()
        rows = part.sort_values("date", ascending=False).head(6)
        lines = [f"{r.date:%d-%b-%Y} {r.kind.upper()} {('BUY' if r.signed > 0 else 'SELL')} "
                 f"{int(abs(r.qty)):,} sh @ {('%.2f' % r.price) if pd.notna(r.price) else 'NA'} by {r.client} "
                 f"[{r.who}] (source: {r.source})" for r in rows.itertuples()]
        out[sym] = {"inst_net": inst, "net": allnet, "lines": lines}
    return out


def insider_evidence(insider: pd.DataFrame | None, symbols: list[str], as_of: pd.Timestamp,
                     days: int) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if insider is None or insider.empty:
        return out
    d = insider[(insider["date"] <= as_of) & (insider["date"] > as_of - pd.Timedelta(days=days))]
    d = d[d["symbol"].isin(symbols)]
    for sym, part in d.groupby("symbol"):
        promo = part[part["category"].str.contains("Promoter", case=False, na=False)]
        buys = promo[promo["txn"].str.contains("Buy", case=False, na=False) &
                     promo["mode"].astype(str).str.contains("Market", case=False, na=False)]
        sells = promo[promo["txn"].str.contains("Sell", case=False, na=False)]
        lines = [f"{r.date:%d-%b-%Y} {r.category} {r.txn} {r.qty:,.0f} sh ({r.mode}) - {r.person} "
                 f"(source: NSE PIT disclosures)" for r in promo.sort_values("date", ascending=False).head(4).itertuples()
                 if pd.notna(r.date)]
        out[sym] = {"promoter_buy": len(buys) > 0, "promoter_sell": len(sells) > 0, "lines": lines}
    return out


def holdings_change(df: pd.DataFrame | None, value_cols: list[str]) -> dict[str, dict]:
    """From your manual CSV: latest two periods per symbol; positive change = more institutional holding."""
    out: dict[str, dict] = {}
    if df is None or df.empty or "symbol" not in df:
        return out
    period = "quarter" if "quarter" in df else ("month" if "month" in df else None)
    if period is None:
        return out
    cols = [c for c in value_cols if c in df]
    if not cols:
        return out
    for sym, part in df.groupby("symbol"):
        part = part.sort_values(period)
        if len(part) < 2:
            continue
        a, b = part.iloc[-2], part.iloc[-1]
        chg = float(sum(b[c] for c in cols) - sum(a[c] for c in cols))
        out[str(sym).strip()] = {"chg": chg, "line": f"{'+'.join(cols)} {a[period]} -> {b[period]}: "
                                                      f"{chg:+.2f} (source: your file)"}
    return out


def institutional_scores(rows: pd.DataFrame, extras: dict, as_of: pd.Timestamp, cfg: dict):
    """Sub-signals for institutional & fundamentals for one scan date (one row per symbol)."""
    syms = rows["symbol"].tolist()
    deals_av = extras.get("deals") is not None
    deals = deal_evidence(extras.get("deals"), syms, as_of, int(cfg["bulk_deal_days"]))
    ins_av = extras.get("insider") is not None
    ins = insider_evidence(extras.get("insider"), syms, as_of, int(cfg["insider_days"]))
    sh = holdings_change(extras.get("manual_shareholding"), ["fii_pct", "dii_pct"])
    mf = holdings_change(extras.get("manual_mf_holdings"), ["mf_pct", "mf_shares"])
    fund = extras.get("manual_fundamentals")
    fund = fund.set_index(fund["symbol"].astype(str).str.strip()) if fund is not None and "symbol" in fund else None

    deal_s, ins_s, hold_s, fund_s = [], [], [], []
    for s in syms:
        if deals_av:
            e = deals.get(s)
            deal_s.append(1.0 if e and e["inst_net"] > 0 else 0.5 if e and e["net"] > 0 else 0.0)
        else:
            deal_s.append(np.nan)
        if ins_av:
            e = ins.get(s)
            ins_s.append(1.0 if e and e["promoter_buy"] and not e["promoter_sell"] else 0.0)
        else:
            ins_s.append(np.nan)
        hs = [v for v in ((sh.get(s) or {}).get("chg"), (mf.get(s) or {}).get("chg")) if v is not None]
        hold_s.append(np.nan if not hs else (1.0 if max(hs) > 0 else 0.0))
        if fund is not None and s in fund.index:
            r = fund.loc[s]
            r = r.iloc[0] if isinstance(r, pd.DataFrame) else r
            sg, pg = r.get("sales_growth_yoy"), r.get("profit_growth_yoy")
            sc = (0.5 if pd.notna(sg) and sg > 10 else 0) + (0.5 if pd.notna(pg) and pg > 15 else 0)
            fund_s.append(sc)
        else:
            fund_s.append(np.nan)
    idx = rows.index
    subs = {
        "institutional": {
            "bulk_block_deal_buying": (0.5, pd.Series(deal_s, index=idx)),
            "promoter_market_buying": (0.25, pd.Series(ins_s, index=idx)),
            "fii_dii_mf_holding_up": (0.25, pd.Series(hold_s, index=idx)),
        },
        "fundamentals": {"sales_profit_growth": (1.0, pd.Series(fund_s, index=idx))},
    }
    evidence = {"deals": deals, "insider": ins, "shareholding": sh, "mf": mf,
                "deals_available": deals_av, "insider_available": ins_av}
    return subs, evidence


def institutional_scores_history(f: pd.DataFrame, deals: pd.DataFrame | None, days: int) -> dict:
    """Backtest version: deal sub-signal for every (symbol, date) from cached deal history."""
    s = pd.Series(np.nan if deals is None else 0.0, index=f.index)
    if deals is not None and not deals.empty:
        d = _clean_deals(deals)
        d["inst"] = np.where(d["who"] == "fund/insurer/FPI name", d["signed"], 0.0)
        daily = d.groupby(["symbol", "date"])[["signed", "inst"]].sum().reset_index()
        for sym, part in daily.groupby("symbol"):
            m = f["symbol"] == sym
            if not m.any():
                continue
            dates = f.loc[m, "date"]
            for r in part.itertuples():
                win = (dates >= r.date) & (dates < r.date + pd.Timedelta(days=days))
                ix = dates[win].index
                val = 1.0 if r.inst > 0 else (0.5 if r.signed > 0 else 0.0)
                s.loc[ix] = np.maximum(s.loc[ix].fillna(0), val)
    return {"institutional": {"bulk_block_deal_buying": (0.5, s),
                              "promoter_market_buying": (0.25, pd.Series(np.nan, index=f.index)),
                              "fii_dii_mf_holding_up": (0.25, pd.Series(np.nan, index=f.index))},
            "fundamentals": {"sales_profit_growth": (1.0, pd.Series(np.nan, index=f.index))}}


# --------------------------------------------------------- combine
def combine(f: pd.DataFrame, subs: dict, weights: dict[str, float]) -> pd.DataFrame:
    out = pd.DataFrame(index=f.index)
    total = pd.Series(0.0, index=f.index)
    avail_max = pd.Series(0.0, index=f.index)
    for cat in CATEGORIES:
        w = float(weights.get(cat, 0))
        items = subs.get(cat, {})
        if not items or w == 0:
            out[f"pts_{cat}"] = 0.0
            continue
        wsum = sum(iw for iw, _ in items.values())
        pts = pd.Series(0.0, index=f.index)
        av = pd.Series(0.0, index=f.index)
        for name, (iw, sc) in items.items():
            sc = sc.reindex(f.index)
            pts += sc.fillna(0) * iw
            av += sc.notna().astype(float) * iw
            out[f"sig_{name}"] = sc
        out[f"pts_{cat}"] = (pts / wsum * w).round(2)
        avail_max += av / wsum * w
        total += pts / wsum * w
    out["score"] = total.round(1)
    out["score_max_available"] = avail_max.round(1)
    return out


def red_flags(f: pd.DataFrame, extras: dict, cfg: dict, as_of: pd.Timestamp | None = None) -> pd.Series:
    """List of red-flag strings per row."""
    flags = [[] for _ in range(len(f))]
    idx = {k: i for i, k in enumerate(f.index)}

    def add(mask, text):
        for k in f.index[mask.fillna(False).to_numpy(bool)]:
            flags[idx[k]].append(text if isinstance(text, str) else text(k))

    ext = float(cfg["extended_above_sma20_pct"])
    add(f["ext_above_sma20_pct"] > ext,
        lambda k: f"EXTENDED: {f.at[k, 'ext_above_sma20_pct']:.1f}% above 20 DMA - don't chase")
    spike = (f["chg_pct"] >= float(cfg["spike_day_pct"])) | (f["rvol"] >= 5)
    weak_del = (f["deliv_pct"] < f["deliv_avg_pct"]) | (f["deliv_pct"] < 30)
    add(spike & weak_del, "SPIKE WITHOUT DELIVERY: big move/volume but delivery below normal (possible operator trap)")
    add(spike & f["deliv_pct"].isna(), "SPIKE: big move/volume, delivery DATA UNAVAILABLE to confirm")
    add(f["churn"], "CHURN AT RESISTANCE: heavy volume, no progress, weak close (possible distribution)")
    dist = (f["updown_vol_ratio"] < 0.8) & (f["close"] < f["ema50"]) & (f["obv_slope20"] < 0)
    add(dist, "DISTRIBUTION FOOTPRINT: more volume on down days, below 50 EMA, OBV falling")
    if "fo_signal" in f:
        add((f["fo_signal"].isin(["SHORT BUILD-UP", "LONG UNWINDING"])) & (f["rvol"] > 1.5),
            lambda k: f"F&O: {f.at[k, 'fo_signal']} on high volume")

    surv = extras.get("asm_gsm")
    if surv is not None:
        add(f["symbol"].isin(surv), "ASM/GSM SURVEILLANCE: excluded")
    bands = extras.get("bands")
    if bands is not None:
        b = f["symbol"].map(bands.set_index("symbol")["band"])
        add(b <= 5, lambda k: f"NARROW CIRCUIT BAND {b.loc[k]:g}% (high-risk / illiquid category)")
        uc = (b.notna()) & (f["chg_pct"] >= b - 0.1) & (f["close"] >= f["high"])
        add(uc, "UPPER CIRCUIT HIT: may not be able to buy/exit at will")
    pledge = extras.get("manual_pledge") if extras.get("manual_pledge") is not None else extras.get("pledge")
    if pledge is not None and "symbol" in pledge and "pledge_pct" in pledge:
        p = f["symbol"].map(pledge.drop_duplicates("symbol").set_index("symbol")["pledge_pct"])
        add(p >= 25, lambda k: f"PROMOTER PLEDGE {p.loc[k]:.1f}% of holding")
    man = extras.get("manual_flags")
    if man is not None and "symbol" in man:
        m = man.groupby("symbol")["flag"].apply(lambda s: "; ".join(map(str, s)))
        add(f["symbol"].isin(m.index), lambda k: f"YOUR FLAG: {m.get(f.at[k, 'symbol'])}")
    # earnings inside the swing window
    events = []
    for key in ("events", "manual_events"):
        ev = extras.get(key)
        if ev is not None and {"symbol", "date"} <= set(ev.columns):
            events.append(ev[["symbol", "date"] + (["purpose"] if "purpose" in ev else [])])
    if events and as_of is not None:
        ev = pd.concat(events, ignore_index=True)
        if "purpose" in ev:
            ev = ev[ev["purpose"].fillna("results").str.contains("result|financial|earning", case=False)]
        win = int(cfg["earnings_warning_days"])
        ev = ev[(ev["date"] >= as_of) & (ev["date"] <= as_of + pd.Timedelta(days=win))]
        nxt = ev.groupby("symbol")["date"].min()
        add(f["symbol"].isin(nxt.index),
            lambda k: f"RESULTS DUE {nxt[f.at[k, 'symbol']]:%d-%b-%Y} (inside {win}-day swing window)")
    return pd.Series(flags, index=f.index)


EXCLUDING = ("ASM/GSM", "NARROW CIRCUIT", "UPPER CIRCUIT", "PROMOTER PLEDGE", "YOUR FLAG", "SPIKE WITHOUT DELIVERY")


def verdict(score: pd.Series, flags: pd.Series, cfg: dict) -> pd.Series:
    plan_min, watch_min = float(cfg["plan_min_score"]), float(cfg["watch_min_score"])
    out = []
    for sc, fl in zip(score, flags):
        txt = " ".join(fl)
        if "SPIKE WITHOUT DELIVERY" in txt or "UPPER CIRCUIT" in txt:
            out.append("OPERATOR TRAP")
        elif "CHURN" in txt or "DISTRIBUTION" in txt or "SHORT BUILD-UP" in txt or "LONG UNWINDING" in txt:
            out.append("DISTRIBUTION")
        elif sc >= plan_min:
            out.append("STRONG ACCUMULATION")
        elif sc >= watch_min:
            out.append("EARLY ACCUMULATION")
        else:
            out.append("NEUTRAL-WATCH")
    return pd.Series(out, index=score.index)


def is_excluded(flags: list[str]) -> bool:
    return any(f.startswith(EXCLUDING) for f in flags)


SIGNAL_LABELS = {
    "rvol": "Relative volume", "up_down_volume": "Up-day vs down-day volume (20d)",
    "pocket_pivots": "Pocket-pivot volume days (10d)", "higher_highs_lows": "Higher highs / higher lows",
    "strong_closes": "Closing near day highs (5d)", "obv_rising": "OBV rising", "ad_line_rising": "A/D line rising",
    "delivery_surge_vs_avg": "Delivery % vs recent average", "delivery_above_50pct": "Delivery % above 50 on up day",
    "delivery_qty_trend": "Delivery qty 5d vs 20d", "delivery_higher_on_up_days": "Delivery higher on up days",
    "futures_oi_buildup": "Futures OI build-up", "rs_vs_nifty_20d": "RS vs Nifty 50 (20d)",
    "rs_vs_nifty_60d": "RS vs Nifty 50 (60d)", "rs_vs_sector_20d": "RS vs own sector (20d)",
    "ema_trend": "Close > 20 EMA > 50 EMA", "rsi_healthy": "RSI 50-70", "above_vwap": "Close above day VWAP",
    "tight_base_near_resistance": "Tight base near resistance", "above_200dma": "Above 200 DMA",
    "sector_uptrend": "Sector above its 50-day average", "sector_rotation_rank": "Sector rank (rotation)",
    "bulk_block_deal_buying": "Bulk/block deal net buying", "promoter_market_buying": "Promoter market purchases",
    "fii_dii_mf_holding_up": "FII/DII/MF holding increased", "sales_profit_growth": "Sales / profit growth",
}
