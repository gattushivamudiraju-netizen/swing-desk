"""Indicators computed for every stock and every day, using only data up to that day.

Everything here is causal (rolling windows look backwards), so the same table
serves the evening scan (last row per stock) and the backtest (every row).
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _g(df: pd.DataFrame, col: str):
    return df.groupby("symbol", sort=False)[col]


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def add_features(panel: pd.DataFrame, nifty: pd.Series | None, cfg: dict) -> pd.DataFrame:
    """panel: symbol,date,open,high,low,close,volume,vwap,deliv_qty,deliv_pct,turnover_lacs,industry"""
    df = panel.sort_values(["symbol", "date"]).reset_index(drop=True).copy()
    rv = int(cfg.get("rvol_lookback", 20))
    dl = int(cfg.get("delivery_lookback", 10))
    rl = int(cfg.get("resistance_lookback", 50))
    g = df.groupby("symbol", sort=False)

    prev_close = g["close"].shift(1)
    df["chg_pct"] = (df["close"] / prev_close - 1) * 100
    df["up"] = df["close"] > prev_close
    df["down"] = df["close"] < prev_close
    df["n_days"] = g.cumcount() + 1

    # --- moving averages / trend
    df["ema20"] = g["close"].transform(lambda s: ema(s, 20))
    df["ema50"] = g["close"].transform(lambda s: ema(s, 50))
    df["sma20"] = g["close"].transform(lambda s: s.rolling(20, min_periods=20).mean())
    df["sma50"] = g["close"].transform(lambda s: s.rolling(50, min_periods=50).mean())
    df["sma200"] = g["close"].transform(lambda s: s.rolling(200, min_periods=200).mean())

    # --- RSI(14), Wilder
    delta = g["close"].diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    df["_gain"], df["_loss"] = gain, loss
    avg_g = _g(df, "_gain").transform(lambda s: s.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean())
    avg_l = _g(df, "_loss").transform(lambda s: s.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean())
    rs = avg_g / avg_l.replace(0, np.nan)
    df["rsi14"] = np.where(avg_l == 0, 100.0, 100 - 100 / (1 + rs))
    df.loc[avg_g.isna(), "rsi14"] = np.nan

    # --- ATR(14) and range contraction
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev_close).abs(),
                    (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    df["_tr"] = tr
    df["atr14"] = _g(df, "_tr").transform(lambda s: s.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean())
    df["atr10"] = _g(df, "_tr").transform(lambda s: s.rolling(10, min_periods=10).mean())
    df["atr50"] = _g(df, "_tr").transform(lambda s: s.rolling(50, min_periods=50).mean())
    df["range20_pct"] = (g["high"].transform(lambda s: s.rolling(20, min_periods=20).max()) /
                         g["low"].transform(lambda s: s.rolling(20, min_periods=20).min()) - 1) * 100

    # --- volume
    df["vol_avg"] = g["volume"].transform(lambda s: s.shift(1).rolling(rv, min_periods=rv).mean())
    df["rvol"] = df["volume"] / df["vol_avg"]
    df["vol_avg10"] = g["volume"].transform(lambda s: s.rolling(10, min_periods=10).mean())
    df["vol_avg50"] = g["volume"].transform(lambda s: s.rolling(50, min_periods=50).mean())
    df["turnover_cr"] = df["turnover_lacs"] / 100.0
    df["turnover_avg_cr"] = _g(df, "turnover_cr").transform(lambda s: s.rolling(20, min_periods=10).mean())
    df["_upvol"] = np.where(df["up"], df["volume"], 0.0)
    df["_dnvol"] = np.where(df["down"], df["volume"], 0.0)
    up20 = _g(df, "_upvol").transform(lambda s: s.rolling(20, min_periods=20).sum())
    dn20 = _g(df, "_dnvol").transform(lambda s: s.rolling(20, min_periods=20).sum())
    df["updown_vol_ratio"] = up20 / dn20.replace(0, np.nan)
    # pocket pivot: up day whose volume beats the largest down-day volume of prior 10 days
    max_dn10 = _g(df, "_dnvol").transform(lambda s: s.shift(1).rolling(10, min_periods=10).max())
    df["_pp"] = (df["up"] & (df["volume"] > max_dn10)).astype(float)
    df["pocket_pivots10"] = _g(df, "_pp").transform(lambda s: s.rolling(10, min_periods=10).sum())

    # --- close location value (1 = closed at high, 0 = at low)
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    df["clv"] = ((df["close"] - df["low"]) / rng).fillna(0.5)
    df["clv5"] = _g(df, "clv").transform(lambda s: s.rolling(5, min_periods=5).mean())

    # --- OBV and Chaikin A/D
    sign = np.sign(delta.fillna(0))
    df["_obvstep"] = sign * df["volume"]
    df["obv"] = _g(df, "_obvstep").cumsum()
    df["_mfv"] = ((df["close"] - df["low"]) - (df["high"] - df["close"])) / rng * df["volume"]
    df["_mfv"] = df["_mfv"].fillna(0)
    df["ad"] = _g(df, "_mfv").cumsum()
    df["obv_slope20"] = _g(df, "obv").diff(20) / df["vol_avg"].replace(0, np.nan)
    df["ad_slope20"] = _g(df, "ad").diff(20) / df["vol_avg"].replace(0, np.nan)
    df["obv_high50"] = df["obv"] >= _g(df, "obv").transform(lambda s: s.rolling(50, min_periods=50).max())

    # --- structure: higher highs / higher lows (last 10 vs previous 10 sessions)
    hi10 = g["high"].transform(lambda s: s.rolling(10, min_periods=10).max())
    lo10 = g["low"].transform(lambda s: s.rolling(10, min_periods=10).min())
    df["hh"] = hi10 > g["high"].transform(lambda s: s.shift(10).rolling(10, min_periods=10).max())
    df["hl"] = lo10 > g["low"].transform(lambda s: s.shift(10).rolling(10, min_periods=10).min())
    df["low10"] = lo10
    df["low20"] = g["low"].transform(lambda s: s.rolling(20, min_periods=20).min())

    # --- resistance (prior N-day high, excluding today) and 52-week high
    df["resistance"] = g["high"].transform(lambda s: s.shift(1).rolling(rl, min_periods=min(rl, 20)).max())
    df["res20"] = g["high"].transform(lambda s: s.shift(1).rolling(20, min_periods=20).max())
    df["high250"] = g["high"].transform(lambda s: s.shift(1).rolling(250, min_periods=60).max())
    df["dist_to_res_pct"] = (df["resistance"] / df["close"] - 1) * 100
    df["breakout"] = df["close"] > df["resistance"]
    df["ext_above_sma20_pct"] = (df["close"] / df["sma20"] - 1) * 100
    df["ret5"] = g["close"].pct_change(5) * 100
    df["ret20"] = g["close"].pct_change(20) * 100
    df["ret60"] = g["close"].pct_change(60) * 100

    # churn: heavy volume, little progress, at resistance (possible distribution)
    df["churn"] = ((df["rvol"] >= 2) & (df["chg_pct"].abs() < 1.0) & (df["clv"] < 0.5) &
                   (df["high"] >= df["resistance"] * 0.98))

    # --- delivery
    df["deliv_avg_pct"] = _g(df, "deliv_pct").transform(lambda s: s.shift(1).rolling(dl, min_periods=dl).mean())
    df["deliv_qty5"] = _g(df, "deliv_qty").transform(lambda s: s.rolling(5, min_periods=5).mean())
    df["deliv_qty20"] = _g(df, "deliv_qty").transform(lambda s: s.rolling(20, min_periods=20).mean())
    df["_dup"] = np.where(df["up"], df["deliv_pct"], np.nan)
    df["_ddn"] = np.where(df["down"], df["deliv_pct"], np.nan)
    df["deliv_up_avg"] = _g(df, "_dup").transform(lambda s: s.rolling(20, min_periods=5).mean())
    df["deliv_dn_avg"] = _g(df, "_ddn").transform(lambda s: s.rolling(20, min_periods=5).mean())

    # --- relative strength vs Nifty 50
    if nifty is not None and len(nifty):
        n = nifty.sort_index()
        df["nifty"] = df["date"].map(n)
        df["nifty_ret20"] = df["date"].map(n.pct_change(20) * 100)
        df["nifty_ret60"] = df["date"].map(n.pct_change(60) * 100)
        df["rs20"] = df["ret20"] - df["nifty_ret20"]
        df["rs60"] = df["ret60"] - df["nifty_ret60"]
    else:
        for c in ("nifty", "nifty_ret20", "nifty_ret60", "rs20", "rs60"):
            df[c] = np.nan

    # --- sector: equal-weight composite of stocks in the same industry
    df["sector_ret20"] = np.nan
    df["sector_above_ma"] = np.nan
    if "industry" in df and df["industry"].notna().any():
        df["_r1"] = df["chg_pct"] / 100
        daily = (df.dropna(subset=["industry"]).groupby(["industry", "date"])
                 .agg(r=("_r1", "mean"), n=("_r1", "count")).reset_index())
        daily = daily[daily["n"] >= 5].sort_values(["industry", "date"])
        daily["lvl"] = daily.groupby("industry")["r"].transform(lambda s: (1 + s.fillna(0)).cumprod())
        daily["sector_ret20"] = daily.groupby("industry")["lvl"].pct_change(20) * 100
        daily["sector_ma50"] = daily.groupby("industry")["lvl"].transform(lambda s: s.rolling(50, min_periods=30).mean())
        daily["sector_above_ma"] = (daily["lvl"] > daily["sector_ma50"]).astype(float)
        daily.loc[daily["sector_ma50"].isna(), "sector_above_ma"] = np.nan
        df = df.drop(columns=["sector_ret20", "sector_above_ma"]).merge(
            daily[["industry", "date", "sector_ret20", "sector_above_ma"]], on=["industry", "date"], how="left")
        df["sector_rs20"] = df["sector_ret20"] - df["nifty_ret20"]
        df["stock_vs_sector20"] = df["ret20"] - df["sector_ret20"]
        # rank sectors each day by 20d return (1 = strongest)
        sec = daily[["industry", "date", "sector_ret20"]].dropna()
        sec["sector_rank"] = sec.groupby("date")["sector_ret20"].rank(ascending=False, method="min")
        sec["sector_count"] = sec.groupby("date")["sector_ret20"].transform("count")
        df = df.merge(sec[["industry", "date", "sector_rank", "sector_count"]], on=["industry", "date"], how="left")
    else:
        for c in ("sector_rs20", "stock_vs_sector20", "sector_rank", "sector_count"):
            df[c] = np.nan

    return df.drop(columns=[c for c in df.columns if c.startswith("_")]).sort_values(
        ["symbol", "date"]).reset_index(drop=True)


def add_fo_features(df: pd.DataFrame, fo: pd.DataFrame | None) -> pd.DataFrame:
    """Long build-up / short covering / short build-up / long unwinding from futures OI."""
    df = df.copy()
    if fo is None or fo.empty:
        df["oi_chg_pct"] = np.nan
        df["fo_signal"] = None
        df["fut_premium_pct"] = np.nan
        return df
    fo = fo.sort_values(["symbol", "date"]).copy()
    fo["oi_chg_pct"] = fo.groupby("symbol")["fut_oi"].pct_change() * 100
    df = df.merge(fo[["symbol", "date", "oi_chg_pct", "premium_pct"]].rename(
        columns={"premium_pct": "fut_premium_pct"}), on=["symbol", "date"], how="left")
    up, oi_up = df["chg_pct"] > 0, df["oi_chg_pct"] > 0
    sig = np.select([up & oi_up, up & ~oi_up, ~up & oi_up, ~up & ~oi_up],
                    ["LONG BUILD-UP", "SHORT COVERING", "SHORT BUILD-UP", "LONG UNWINDING"], default=None)
    df["fo_signal"] = np.where(df["oi_chg_pct"].notna(), sig, None)
    return df


def market_regime(feat: pd.DataFrame, nifty: pd.Series | None) -> pd.DataFrame:
    """Per date: Nifty vs its 50 DMA, breadth (% of stocks above their 50 DMA), regime label."""
    breadth = (feat.dropna(subset=["sma50"]).assign(a=lambda d: d["close"] > d["sma50"])
               .groupby("date")["a"].mean() * 100)
    out = pd.DataFrame({"breadth_pct": breadth})
    if nifty is not None and len(nifty):
        n = nifty.sort_index()
        out["nifty"] = n
        out["nifty_sma50"] = n.rolling(50, min_periods=50).mean()
        out["nifty_above_50dma"] = np.where(out["nifty_sma50"].isna(), np.nan,
                                            (out["nifty"] > out["nifty_sma50"]).astype(float))
    else:
        out["nifty"] = np.nan
        out["nifty_sma50"] = np.nan
        out["nifty_above_50dma"] = np.nan

    def label(r):
        above = r["nifty_above_50dma"]
        b = r["breadth_pct"]
        if pd.isna(above):
            return "UNKNOWN" if pd.isna(b) else ("RISK-ON" if b >= 55 else "CAUTION" if b >= 40 else "RISK-OFF")
        if above and b >= 50:
            return "RISK-ON"
        if not above and b < 40:
            return "RISK-OFF"
        return "CAUTION"

    out["regime"] = out.apply(label, axis=1)
    return out
