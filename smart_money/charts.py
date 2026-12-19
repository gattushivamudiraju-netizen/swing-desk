"""Chart data for the website: daily candles per stock, with the pattern lines and trade levels.

Written after the evening scan to data/charts/<SYMBOL>.json (and copied to the site).
Drawings use the same rules as smart_money/patterns.py, so the lines show exactly what
the scanner saw. 15-minute candles (data/charts_intraday/) need the Upstox token.
"""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .patterns import PATTERNS

log = logging.getLogger(__name__)
KEEP_DAYS = 320
C_BOX, C_RES, C_SUP, C_TREND, C_FLAG = "#7dbbff", "#f8c062", "#ff8a8a", "#a78bfa", "#5fe08e"


def _r(v, d=2):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) else round(f, d)


def _ds(x) -> str:
    return str(pd.Timestamp(x).date())


def _argmax_date(dates, vals, lo, hi):
    seg = vals[lo:hi]
    if len(seg) == 0 or np.all(np.isnan(seg)):
        return None
    return dates[lo + int(np.nanargmax(seg))]


def _argmin_date(dates, vals, lo, hi):
    seg = vals[lo:hi]
    if len(seg) == 0 or np.all(np.isnan(seg)):
        return None
    return dates[lo + int(np.nanargmin(seg))]


def drawings_for(d: pd.DataFrame) -> list[dict]:
    """d: one stock's rows (sorted by date) with pattern columns. Drawings for its last day."""
    if len(d) < 25:
        return []
    i = len(d) - 1
    dates = [_ds(x) for x in d["date"]]
    h, lo_, c = d["high"].to_numpy(float), d["low"].to_numpy(float), d["close"].to_numpy(float)
    last = d.iloc[i]
    out: list[dict] = []

    def line(label, color, p1, p2, style="solid"):
        if p1[0] and p2[0] and p1[0] < p2[0] and p1[1] is not None and p2[1] is not None:
            out.append({"type": "line", "label": label, "color": color, "style": style,
                        "points": [[p1[0], _r(p1[1])], [p2[0], _r(p2[1])]]})

    def box(label, color, i0, i1, top, bot):
        if i0 < i1:
            out.append({"type": "box", "label": label, "color": color, "from": dates[i0], "to": dates[i1],
                        "top": _r(top), "bottom": _r(bot)})

    def mark(text, color, pos="belowBar", shape="arrowUp"):
        out.append({"type": "marker", "date": dates[i], "text": text, "color": color, "position": pos, "shape": shape})

    if last.get("pat_consolidation_breakout"):
        top, bot = np.nanmax(h[i - 10:i]), np.nanmin(lo_[i - 10:i])
        box("Consolidation range", C_BOX, i - 10, i - 1, top, bot)
        line("Range top", C_RES, (dates[i - 10], top), (dates[i], top), "dashed")
        mark("Consolidation breakout", C_FLAG)
    if last.get("pat_tight_base"):
        box("Tight base", C_BOX, i - 9, i, np.nanmax(h[i - 9:i + 1]), np.nanmin(lo_[i - 9:i + 1]))
    res = last.get("resistance")
    if pd.notna(res) and (last.get("pat_tight_base") or last.get("pat_range_breakout") or last.get("pat_pullback_ema20")):
        d0 = _argmax_date(dates, h, max(0, i - 50), i)
        line("50-day high", C_RES, (d0, res), (dates[i], res), "dashed")
    if last.get("pat_range_breakout"):
        mark("50-day high breakout", C_FLAG)
    if last.get("pat_high52_breakout") and pd.notna(last.get("high250")):
        d0 = _argmax_date(dates, h, max(0, i - 250), i)
        line("52-week high", C_RES, (d0, last["high250"]), (dates[i], last["high250"]), "dashed")
        mark("52-week high breakout", C_FLAG)
    if last.get("pat_bull_flag"):
        line("Flag pole", C_FLAG, (dates[i - 15], c[i - 15]), (dates[i - 5], c[i - 5]))
        box("Flag", C_BOX, i - 4, i, np.nanmax(h[i - 4:i + 1]), np.nanmin(lo_[i - 4:i + 1]))
    if last.get("pat_pullback_ema20"):
        mark("Pullback to 20-day avg", C_BOX)
    if last.get("pat_breakdown"):
        sup = np.nanmin(lo_[i - 20:i])
        d0 = _argmin_date(dates, lo_, i - 20, i)
        line("20-day low (support)", C_SUP, (d0, sup), (dates[i], sup), "dashed")
        mark("Breakdown", C_SUP, "aboveBar", "arrowDown")
    if last.get("pat_uptrend"):
        a = _argmin_date(dates, lo_, i - 19, i - 9)
        b = _argmin_date(dates, lo_, i - 9, i + 1)
        if a and b:
            line("Higher lows", C_TREND, (a, lo_[dates.index(a)]), (b, lo_[dates.index(b)]))
        a = _argmax_date(dates, h, i - 19, i - 9)
        b = _argmax_date(dates, h, i - 9, i + 1)
        if a and b:
            line("Higher highs", C_TREND, (a, h[dates.index(a)]), (b, h[dates.index(b)]))
    for key, text, color, pos, shape in (("pocket_pivot", "Pocket pivot", C_FLAG, "belowBar", "circle"),
                                         ("gap_up", "Gap up", C_FLAG, "belowBar", "arrowUp"),
                                         ("nr7", "NR7", C_BOX, "aboveBar", "square"),
                                         ("inside_day", "Inside day", C_BOX, "aboveBar", "square"),
                                         ("churn", "Churn", C_SUP, "aboveBar", "arrowDown")):
        if last.get(f"pat_{key}"):
            mark(text, color, pos, shape)
    return out


def levels_for(stock: dict) -> list[dict]:
    pb = stock.get("pb")
    if pb:
        return [{"label": "Buy above", "price": pb.get("trigger"), "color": "#7dbbff"},
                {"label": "No chase above", "price": pb.get("chase_max"), "color": "#f8c062", "style": "dashed"},
                {"label": "Stop-loss", "price": pb.get("stop"), "color": "#ff6b6b"},
                {"label": "Target", "price": pb.get("t1"), "color": "#22c55e"}]
    pl = stock.get("plan")
    if pl:
        return [{"label": "Entry", "price": pl.get("trigger") or (pl.get("entry_zone") or [None])[0], "color": "#7dbbff"},
                {"label": "Stop-loss", "price": pl.get("stop"), "color": "#ff6b6b"},
                {"label": "Target 1", "price": pl.get("t1"), "color": "#22c55e"},
                {"label": "Target 2", "price": pl.get("t2"), "color": "#22c55e", "style": "dashed"}]
    out = []
    if stock.get("resistance"):
        out.append({"label": "Resistance (50-day high)", "price": stock["resistance"], "color": "#f8c062", "style": "dashed"})
    if stock.get("support"):
        out.append({"label": "Support (10-day low)", "price": stock["support"], "color": "#ff6b6b", "style": "dashed"})
    return out


def build_all(feat: pd.DataFrame, snap: dict, out_dir: Path, extra_symbols=()) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    stocks = {s["symbol"]: s for s in snap.get("stocks", [])}
    syms = set(stocks) | set(extra_symbols)
    for lst in (snap.get("pattern_today") or {}).values():
        syms |= {x["symbol"] for x in lst}
    eod = snap.get("eod_date")
    n = 0
    keep = set()
    for sym, d in feat[feat["symbol"].isin(syms)].groupby("symbol", sort=False):
        d = d.sort_values("date")
        if eod:
            d = d[d["date"] <= pd.Timestamp(eod)]
        d = d.tail(KEEP_DAYS).reset_index(drop=True)
        if d.empty:
            continue
        st = stocks.get(sym, {})
        last = d.iloc[-1]
        pats = [{"key": k, "name": v[0], "why": v[1], "kind": v[2]} for k, v in PATTERNS.items() if bool(last.get(f"pat_{k}", False))]
        obj = {
            "symbol": sym, "company": st.get("company") or (None if pd.isna(last.get("company")) else last.get("company")),
            "eod_date": eod, "source": "NSE end-of-day",
            "candles": [[_ds(r.date), _r(r.open), _r(r.high), _r(r.low), _r(r.close), int(r.volume) if pd.notna(r.volume) else 0]
                        for r in d.itertuples()],
            "ema20": [[_ds(a), _r(b)] for a, b in zip(d["date"], d["ema20"]) if pd.notna(b)],
            "sma50": [[_ds(a), _r(b)] for a, b in zip(d["date"], d["sma50"]) if pd.notna(b)],
            "drawings": drawings_for(d), "levels": [x for x in levels_for(st) if x.get("price")],
            "patterns": pats,
        }
        safe = "".join(ch for ch in sym if ch.isalnum() or ch in "-_&")
        (out_dir / f"{safe}.json").write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
        keep.add(f"{safe}.json")
        n += 1
    for p in out_dir.glob("*.json"):        # charts of stocks that left every list
        if p.name not in keep:
            p.unlink()
    return n


def build_intraday(client, symbols: list[str], out_dir: Path, minutes: int = 15, days: int = 7) -> int:
    """15-minute candles from Upstox (needs the token). Times are IST clock times."""
    out_dir.mkdir(parents=True, exist_ok=True)
    keys = client.keys_for(symbols)
    end, start = date.today(), date.today() - timedelta(days=days)
    n = 0
    for sym, key in keys.items():
        try:
            parts = [client.minute_candles(key, minutes, start, end - timedelta(days=1))]
            try:
                parts.append(client.intraday_today(key, minutes))
            except Exception:  # noqa: BLE001 - before the open there is no intraday data yet
                pass
            df = pd.concat([p for p in parts if p is not None and not p.empty], ignore_index=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("intraday candles for %s failed: %s", sym, exc)
            continue
        if df.empty:
            continue
        ts = pd.to_datetime(df["ts"])
        if ts.dt.tz is not None:
            ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        df = df.assign(ts=ts).drop_duplicates("ts").sort_values("ts")
        # epoch seconds of the IST clock time, so the chart's time axis reads in IST
        epoch = ((df["ts"] - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).astype(int)
        obj = {"symbol": sym, "minutes": minutes, "source": "Upstox",
               "candles": [[int(e), _r(r.open), _r(r.high), _r(r.low), _r(r.close), int(r.volume or 0)]
                           for e, r in zip(epoch, df.itertuples())]}
        safe = "".join(ch for ch in sym if ch.isalnum() or ch in "-_&")
        (out_dir / f"{safe}.json").write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
        n += 1
    return n
