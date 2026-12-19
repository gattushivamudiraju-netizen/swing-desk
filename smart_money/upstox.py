"""Upstox API: login, instruments, historical candles, quotes and the live feed.

Docs: https://upstox.com/developer/api-documentation/
* Access tokens are valid for one trading day (until ~3:30 AM next day), so
  `python -m smart_money login` is run once each morning.
* This app only READS market data. It never calls any order API.
"""
from __future__ import annotations

import gzip
import json
import logging
import time
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

log = logging.getLogger(__name__)

API = "https://api.upstox.com"
INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"

# Upstox index keys for the indices we use for relative strength / sectors
INDEX_KEYS = {
    "Nifty 50": "NSE_INDEX|Nifty 50",
    "Nifty Bank": "NSE_INDEX|Nifty Bank",
    "Nifty IT": "NSE_INDEX|Nifty IT",
    "Nifty Auto": "NSE_INDEX|Nifty Auto",
    "Nifty Pharma": "NSE_INDEX|Nifty Pharma",
    "Nifty FMCG": "NSE_INDEX|Nifty FMCG",
    "Nifty Metal": "NSE_INDEX|Nifty Metal",
    "Nifty Realty": "NSE_INDEX|Nifty Realty",
    "Nifty Energy": "NSE_INDEX|Nifty Energy",
    "Nifty Media": "NSE_INDEX|Nifty Media",
    "Nifty Financial Services": "NSE_INDEX|Nifty Fin Service",
    "Nifty PSU Bank": "NSE_INDEX|Nifty PSU Bank",
    "Nifty Healthcare Index": "NSE_INDEX|NIFTY HEALTHCARE",
    "Nifty Consumer Durables": "NSE_INDEX|NIFTY CONSR DURBL",
    "Nifty Oil & Gas": "NSE_INDEX|NIFTY OIL AND GAS",
    "Nifty Infrastructure": "NSE_INDEX|Nifty Infra",
    "Nifty Commodities": "NSE_INDEX|Nifty Commodities",
}


class UpstoxError(RuntimeError):
    pass


class UpstoxClient:
    def __init__(self, access_token: str | None, cache_dir: Path, timeout: int = 20):
        self.token = access_token
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})
        self._instruments: pd.DataFrame | None = None
        self._calls: list[float] = []

    # ------------------------------------------------------------ auth
    @staticmethod
    def login_url(api_key: str, redirect_uri: str) -> str:
        q = urllib.parse.urlencode({"response_type": "code", "client_id": api_key,
                                    "redirect_uri": redirect_uri})
        return f"{API}/v2/login/authorization/dialog?{q}"

    @staticmethod
    def exchange_code(api_key: str, api_secret: str, redirect_uri: str, code: str) -> str:
        r = requests.post(
            f"{API}/v2/login/authorization/token",
            headers={"Accept": "application/json",
                     "Content-Type": "application/x-www-form-urlencoded"},
            data={"code": code, "client_id": api_key, "client_secret": api_secret,
                  "redirect_uri": redirect_uri, "grant_type": "authorization_code"},
            timeout=20,
        )
        if r.status_code != 200:
            raise UpstoxError(f"Token exchange failed: HTTP {r.status_code} {r.text[:200]}")
        token = r.json().get("access_token")
        if not token:
            raise UpstoxError("Token exchange returned no access_token")
        return token

    # ------------------------------------------------------------ http
    def _throttle(self):
        # stay well under 50/s, 500/min (historical candle limits)
        now = time.time()
        self._calls = [t for t in self._calls if now - t < 60]
        if len(self._calls) >= 400:
            time.sleep(60 - (now - self._calls[0]) + 0.1)
        if self._calls and now - self._calls[-1] < 0.05:
            time.sleep(0.05)
        self._calls.append(time.time())

    def get(self, path: str, params: dict | None = None) -> dict:
        if not self.token:
            raise UpstoxError("No UPSTOX_ACCESS_TOKEN. Run: python -m smart_money login")
        self._throttle()
        r = self.session.get(f"{API}{path}", params=params, timeout=self.timeout,
                             headers={"Authorization": f"Bearer {self.token}"})
        if r.status_code == 401:
            raise UpstoxError("Upstox token expired or invalid. Run: python -m smart_money login")
        if r.status_code == 429:
            time.sleep(2)
            return self.get(path, params)
        if r.status_code != 200:
            raise UpstoxError(f"Upstox {path}: HTTP {r.status_code} {r.text[:200]}")
        return r.json()

    def check_token(self) -> bool:
        # A market quote call works with both the daily login token and the
        # one-year read-only Analytics Token (which cannot call the user/profile API).
        try:
            self.get("/v2/market-quote/ltp", {"instrument_key": "NSE_INDEX|Nifty 50"})
            return True
        except UpstoxError as exc:
            log.error("%s", exc)
            return False

    # ------------------------------------------------------------ instruments
    def instruments(self) -> pd.DataFrame:
        if self._instruments is not None:
            return self._instruments
        path = self.cache / "upstox_NSE.json.gz"
        if not path.exists() or time.time() - path.stat().st_mtime > 20 * 3600:
            r = requests.get(INSTRUMENTS_URL, timeout=60)
            r.raise_for_status()
            path.write_bytes(r.content)
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            rows = json.load(fh)
        df = pd.DataFrame(rows)
        eq = df[(df.get("segment") == "NSE_EQ") & (df.get("instrument_type") == "EQ")]
        self._instruments = eq[["instrument_key", "trading_symbol", "name", "isin"]].rename(
            columns={"trading_symbol": "symbol"}).drop_duplicates("symbol")
        return self._instruments

    def keys_for(self, symbols: list[str]) -> dict[str, str]:
        inst = self.instruments().set_index("symbol")["instrument_key"]
        return {s: inst[s] for s in symbols if s in inst.index}

    # ------------------------------------------------------------ candles
    def daily_candles(self, instrument_key: str, start: date, end: date) -> pd.DataFrame:
        key = urllib.parse.quote(instrument_key, safe="")
        data = self.get(f"/v3/historical-candle/{key}/days/1/{end:%Y-%m-%d}/{start:%Y-%m-%d}")
        return _candles_df(data)

    def minute_candles(self, instrument_key: str, minutes: int, start: date, end: date) -> pd.DataFrame:
        key = urllib.parse.quote(instrument_key, safe="")
        data = self.get(f"/v3/historical-candle/{key}/minutes/{minutes}/{end:%Y-%m-%d}/{start:%Y-%m-%d}")
        return _candles_df(data)

    def intraday_today(self, instrument_key: str, minutes: int = 5) -> pd.DataFrame:
        key = urllib.parse.quote(instrument_key, safe="")
        data = self.get(f"/v3/historical-candle/intraday/{key}/minutes/{minutes}")
        return _candles_df(data)

    # ------------------------------------------------------------ quotes
    def full_quotes(self, instrument_keys: list[str]) -> dict:
        """Full market quotes (last price, OHLC, volume, average price) - up to 500 keys."""
        out: dict = {}
        for i in range(0, len(instrument_keys), 450):
            chunk = instrument_keys[i:i + 450]
            data = self.get("/v2/market-quote/quotes", {"instrument_key": ",".join(chunk)})
            for _, q in (data.get("data") or {}).items():
                key = q.get("instrument_token") or q.get("instrument_key")
                if key:
                    out[key] = q
        return out


def _candles_df(data: dict) -> pd.DataFrame:
    rows = (data.get("data") or {}).get("candles") or []
    cols = ["ts", "open", "high", "low", "close", "volume", "oi"]
    df = pd.DataFrame(rows, columns=cols[:len(rows[0])] if rows else cols)
    if df.empty:
        return df
    df["ts"] = pd.to_datetime(df["ts"])
    return df.sort_values("ts").reset_index(drop=True)


def build_panel_from_upstox(client: UpstoxClient, symbols: list[str], days: int,
                            end: date | None = None) -> pd.DataFrame:
    """Fallback daily panel when NSE archives are blocked. No delivery data here."""
    end = end or date.today()
    start = end - timedelta(days=int(days * 1.5) + 10)
    frames = []
    for sym, key in client.keys_for(symbols).items():
        try:
            c = client.daily_candles(key, start, end)
        except UpstoxError as exc:
            log.warning("%s: %s", sym, exc)
            continue
        if c.empty:
            continue
        c["date"] = c["ts"].dt.tz_localize(None).dt.normalize() if c["ts"].dt.tz is not None else c["ts"].dt.normalize()
        c["symbol"] = sym
        frames.append(c[["symbol", "date", "open", "high", "low", "close", "volume"]])
    if not frames:
        return pd.DataFrame()
    panel = pd.concat(frames, ignore_index=True)
    panel["series"] = "EQ"
    panel["vwap"] = float("nan")
    panel["deliv_qty"] = float("nan")
    panel["deliv_pct"] = float("nan")
    panel["turnover_lacs"] = panel["close"] * panel["volume"] / 1e5
    panel["prev_close"] = panel.groupby("symbol")["close"].shift(1)
    return panel


def parse_feed_message(msg: dict) -> list[dict]:
    """Turn one decoded Upstox v3 FeedResponse dict into simple tick dicts.

    Structure (MarketDataFeedV3.proto): feeds[key].fullFeed.marketFF has
    ltpc{ltp,ltt,cp}, marketOHLC.ohlc[{interval:'1d',open,high,low,close,vol}],
    atp (average traded price = today's VWAP), vtt (volume traded today).
    int64 fields arrive as strings after MessageToDict.
    """
    ticks = []
    for key, feed in (msg.get("feeds") or {}).items():
        ff = (feed.get("fullFeed") or {}).get("marketFF")
        if ff is None:
            ff = (feed.get("fullFeed") or {}).get("indexFF")
        ltpc = (ff or {}).get("ltpc") or feed.get("ltpc") or {}
        if not ltpc:
            continue
        tick = {"key": key, "ltp": _f(ltpc.get("ltp")), "cp": _f(ltpc.get("cp")),
                "ltt": _i(ltpc.get("ltt")), "atp": None, "vtt": None,
                "day_open": None, "day_high": None, "day_low": None}
        if ff:
            tick["atp"] = _f(ff.get("atp"))
            tick["vtt"] = _f(ff.get("vtt"))
            tick["tbq"] = _f(ff.get("tbq"))
            tick["tsq"] = _f(ff.get("tsq"))
            for o in ((ff.get("marketOHLC") or {}).get("ohlc") or []):
                if o.get("interval") == "1d":
                    tick["day_open"] = _f(o.get("open"))
                    tick["day_high"] = _f(o.get("high"))
                    tick["day_low"] = _f(o.get("low"))
                    if tick["vtt"] is None:
                        tick["vtt"] = _f(o.get("vol"))
        ticks.append(tick)
    return ticks


def parse_quote(key: str, q: dict) -> dict:
    """Same tick shape from a REST full-quote (polling fallback)."""
    ohlc = q.get("ohlc") or {}
    ltp = _f(q.get("last_price"))
    chg = _f(q.get("net_change"))
    ltt = _i(q.get("last_trade_time"))
    if ltt is None and q.get("timestamp"):
        try:
            ltt = int(pd.Timestamp(q["timestamp"]).tz_convert("UTC").timestamp() * 1000)
        except (ValueError, TypeError):
            ltt = None
    return {"key": key, "ltp": ltp, "cp": (ltp - chg) if (ltp is not None and chg is not None) else None,
            "ltt": ltt, "atp": _f(q.get("average_price")), "vtt": _f(q.get("volume")),
            "day_open": _f(ohlc.get("open")), "day_high": _f(ohlc.get("high")),
            "day_low": _f(ohlc.get("low")),
            "tbq": _f(q.get("total_buy_quantity")), "tsq": _f(q.get("total_sell_quantity"))}


def _f(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None
