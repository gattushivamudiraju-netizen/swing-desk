"""Yahoo Finance prices (free, no account): the starting price source before an Upstox token is set.

* Quotes come from Yahoo's public chart endpoint, one stock per call. Yahoo's NSE
  prices can lag the exchange by a few minutes and Yahoo gives no VWAP, so every
  figure from here is labelled "Yahoo (may be delayed)".
* Daily candles from Yahoo are only a fallback for the price history when NSE's
  archives can't be downloaded. Yahoo has no delivery % (that stays DATA UNAVAILABLE).
* This is an unofficial endpoint: it can rate-limit or change. Failures return
  nothing and the page shows the stock without a live price.
"""
from __future__ import annotations

import logging
import time
from datetime import date

import pandas as pd
import requests

log = logging.getLogger(__name__)

BASE = "https://query1.finance.yahoo.com/v8/finance/chart/"
NIFTY = "^NSEI"
SOURCE = "Yahoo (may be delayed)"


def ysym(symbol: str) -> str:
    return symbol if symbol.startswith("^") or symbol.endswith(".NS") else f"{symbol}.NS"


class YahooClient:
    def __init__(self, timeout: int = 15, min_gap: float = 0.35):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131 Mobile Safari/537.36",
                               "Accept": "application/json"})
        self.timeout = timeout
        self.min_gap = min_gap
        self._last = 0.0
        self.blocked_until = 0.0

    def _warm(self) -> None:
        """Get Yahoo's session cookie and crumb, as a browser would. Shared servers are often
        rate-limited without them."""
        self._warmed = True
        try:
            self.s.get("https://fc.yahoo.com", timeout=self.timeout, allow_redirects=True)
            r = self.s.get("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=self.timeout)
            if r.status_code == 200 and r.text and "<" not in r.text:
                self.crumb = r.text.strip()
        except requests.RequestException as exc:
            log.debug("yahoo warm-up: %s", exc)

    def _get(self, symbol: str, params: dict) -> dict | None:
        if time.time() < self.blocked_until:
            return None
        for attempt in range(3):
            wait = self.min_gap - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            host = BASE if attempt % 2 == 0 else BASE.replace("query1", "query2")
            p = dict(params, **({"crumb": self.crumb} if getattr(self, "crumb", None) else {}))
            try:
                r = self.s.get(host + requests.utils.quote(ysym(symbol)), params=p, timeout=self.timeout)
            except requests.RequestException as exc:
                log.debug("yahoo %s: %s", symbol, exc)
                return None
            if r.status_code == 429:
                if not getattr(self, "_warmed", False):
                    self._warm()
                time.sleep(2 + 3 * attempt)
                continue
            break
        else:
            log.warning("Yahoo is rate-limiting - pausing Yahoo requests for 2 minutes")
            self.blocked_until = time.time() + 120
            return None
        if r.status_code != 200:
            return None
        try:
            res = (r.json().get("chart") or {}).get("result") or []
        except ValueError:
            return None
        return res[0] if res else None

    def tick(self, symbol: str, key: str | None = None) -> dict | None:
        """Latest price in the same tick shape the Upstox parsers return."""
        d = self._get(symbol, {"range": "1d", "interval": "5m"})
        if not d:
            return None
        m = d.get("meta") or {}
        ltp = _f(m.get("regularMarketPrice"))
        if ltp is None:
            return None
        cp = _f(m.get("chartPreviousClose")) or _f(m.get("previousClose"))
        t = m.get("regularMarketTime")
        vol = _f(m.get("regularMarketVolume"))
        if vol is None:
            try:
                vol = float(sum(v for v in ((d.get("indicators") or {}).get("quote") or [{}])[0].get("volume") or [] if v))
            except (TypeError, ValueError):
                vol = None
        return {"key": key or symbol, "ltp": ltp, "cp": cp, "ltt": int(t) * 1000 if t else None,
                "atp": None, "vtt": vol, "day_open": None,
                "day_high": _f(m.get("regularMarketDayHigh")), "day_low": _f(m.get("regularMarketDayLow"))}

    def intraday(self, symbol: str, minutes: int = 15, days: int = 5) -> pd.DataFrame:
        """Intraday candles (IST clock times). Yahoo keeps 15-minute bars for about 60 days."""
        d = self._get(symbol, {"range": f"{days}d", "interval": f"{minutes}m"})
        if not d or not d.get("timestamp"):
            return pd.DataFrame()
        q = ((d.get("indicators") or {}).get("quote") or [{}])[0]
        df = pd.DataFrame({"ts": pd.to_datetime(d["timestamp"], unit="s", utc=True), "open": q.get("open"),
                           "high": q.get("high"), "low": q.get("low"), "close": q.get("close"),
                           "volume": q.get("volume")}).dropna(subset=["close"])
        df["ts"] = df["ts"].dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        return df.reset_index(drop=True)

    def daily(self, symbol: str, years: int = 2) -> pd.DataFrame:
        d = self._get(symbol, {"range": f"{years}y", "interval": "1d"})
        if not d or not d.get("timestamp"):
            return pd.DataFrame()
        q = ((d.get("indicators") or {}).get("quote") or [{}])[0]
        df = pd.DataFrame({"ts": pd.to_datetime(d["timestamp"], unit="s", utc=True), "open": q.get("open"),
                           "high": q.get("high"), "low": q.get("low"), "close": q.get("close"),
                           "volume": q.get("volume")}).dropna(subset=["close"])
        df["date"] = (df["ts"].dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)).dt.normalize()
        return df.drop(columns="ts").drop_duplicates("date", keep="last")


def build_panel_from_yahoo(client: YahooClient, symbols: list[str], progress=None) -> pd.DataFrame:
    """Daily panel (same columns as the Upstox fallback) from Yahoo. No delivery data."""
    frames = []
    for i, sym in enumerate(symbols, 1):
        c = client.daily(sym)
        if not c.empty:
            c["symbol"] = sym
            frames.append(c)
        if progress and i % 50 == 0:
            progress(f"  Yahoo price history {i}/{len(symbols)}")
    if not frames:
        return pd.DataFrame()
    panel = pd.concat(frames, ignore_index=True)
    panel["series"] = "EQ"
    panel["vwap"] = float("nan")
    panel["deliv_qty"] = float("nan")
    panel["deliv_pct"] = float("nan")
    panel["turnover_lacs"] = panel["close"] * panel["volume"] / 1e5
    panel = panel.sort_values(["symbol", "date"])
    panel["prev_close"] = panel.groupby("symbol")["close"].shift(1)
    return panel


def _f(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None
