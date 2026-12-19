"""NSE public data: download, cache and parse.

What works without a login (public archive files on nsearchives.nseindia.com):
  * sec_bhavdata_full_DDMMYYYY.csv  - daily OHLC, VWAP (AVG_PRICE), delivery qty and %
  * ind_close_all_DDMMYYYY.csv      - daily close of every NSE index (Nifty 50, sectors)
  * BhavCopy_NSE_FO_..._YYYYMMDD    - F&O bhavcopy with open interest (UDiFF format)
  * content/equities/bulk.csv, block.csv - today's bulk and block deals
  * content/indices/ind_nifty500list.csv - Nifty 500 members with industry
  * content/equities/sec_list.csv   - price bands (circuit limits)

What needs NSE's website session cookies (www.nseindia.com/api/...): historical
bulk/block deals, insider (PIT) trades, ASM/GSM lists, event calendar, pledge data,
FII/DII daily flows. These are fetched best-effort: NSE often blocks scripts, and
when it does the report marks that evidence DATA UNAVAILABLE instead of guessing.

Be polite: about one request per second, everything cached on disk.
"""
from __future__ import annotations

import io
import json
import logging
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

log = logging.getLogger(__name__)

ARCHIVE = "https://nsearchives.nseindia.com"
WEB = "https://www.nseindia.com"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}

MISSING_MARK = b"__NOT_AVAILABLE__"


class NSEClient:
    def __init__(self, cache_dir: Path, delay: float = 1.0, timeout: int = 30):
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.delay = delay
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self._warmed = False
        self._last = 0.0
        self.fail_streak = 0
        self.unreachable = False   # set after repeated connection failures, so a blocked run ends fast

    # ------------------------------------------------------------------ http
    def _sleep(self):
        wait = self.delay - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def warm_up(self):
        """Visit the home page once so NSE sets its session cookies."""
        if self._warmed or self.unreachable:
            return
        self._warmed = True
        try:
            self._sleep()
            self.session.get(WEB, timeout=self.timeout)
            self._sleep()
            self.session.get(f"{WEB}/market-data/live-equity-market", timeout=self.timeout)
        except requests.RequestException as exc:
            log.warning("NSE warm-up failed: %s", exc)

    def get_bytes(self, url: str, retries: int = 3) -> bytes | None:
        """GET with retries. Returns None on 404 (holiday / not published yet) or when NSE is unreachable."""
        if self.unreachable:
            return None
        for attempt in range(retries):
            try:
                self._sleep()
                r = self.session.get(url, timeout=self.timeout)
                if r.status_code == 404:
                    self.fail_streak = 0
                    self.block_streak = 0
                    return None
                if r.status_code in (401, 403):
                    # NSE refuses some networks (often cloud servers). Stop after a few refusals in a row
                    # so a blocked run moves on to the fallback instead of retrying for an hour.
                    self.block_streak = getattr(self, "block_streak", 0) + 1
                    if self.block_streak >= 6:
                        self.unreachable = True
                        log.error("NSE is refusing downloads from this network - stopping NSE downloads")
                        return None
                    self._warmed = False
                    self.warm_up()
                    continue
                r.raise_for_status()
                self.fail_streak = 0
                self.block_streak = 0
                return r.content
            except (requests.ConnectionError, requests.Timeout) as exc:
                self.fail_streak += 1
                log.debug("GET %s failed (%s), attempt %d", url, exc, attempt + 1)
                if self.fail_streak >= 6:
                    self.unreachable = True
                    log.error("NSE is not reachable from this network right now - stopping NSE downloads")
                    return None
                time.sleep(1.5 * (attempt + 1))
            except requests.RequestException as exc:
                log.debug("GET %s failed (%s), attempt %d", url, exc, attempt + 1)
                time.sleep(1.5 * (attempt + 1))
        log.warning("Could not download %s", url)
        return None

    def get_json(self, path: str) -> object | None:
        self.warm_up()
        raw = self.get_bytes(f"{WEB}{path}")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            log.warning("NSE returned non-JSON for %s (likely blocked)", path)
            return None

    def cached(self, rel: str, url: str, max_age_hours: float | None = None,
               remember_missing: bool = True) -> bytes | None:
        """Download once and keep. `remember_missing` stores a marker for 404s of past dates."""
        path = self.cache / rel
        if path.exists():
            age_h = (time.time() - path.stat().st_mtime) / 3600
            if max_age_hours is None or age_h < max_age_hours:
                data = path.read_bytes()
                return None if data == MISSING_MARK else data
        data = self.get_bytes(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        if data is None:
            if remember_missing and not self.unreachable and self.fail_streak == 0 and not getattr(self, "block_streak", 0):
                path.write_bytes(MISSING_MARK)
            return None
        path.write_bytes(data)
        return data

    # ------------------------------------------------------------- archives
    def bhavdata_full(self, d: date) -> pd.DataFrame | None:
        name = f"sec_bhavdata_full_{d:%d%m%Y}.csv"
        recent = (date.today() - d).days <= 1
        raw = self.cached(f"bhav/{name}", f"{ARCHIVE}/products/content/{name}",
                          remember_missing=not recent)
        return parse_bhavdata_full(raw) if raw else None

    def index_close(self, d: date) -> pd.DataFrame | None:
        name = f"ind_close_all_{d:%d%m%Y}.csv"
        recent = (date.today() - d).days <= 1
        raw = self.cached(f"indices/{name}", f"{ARCHIVE}/content/indices/{name}",
                          remember_missing=not recent)
        return parse_index_close(raw) if raw else None

    def fo_bhavcopy(self, d: date) -> pd.DataFrame | None:
        name = f"BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
        recent = (date.today() - d).days <= 1
        raw = self.cached(f"fo/{name}", f"{ARCHIVE}/content/fo/{name}",
                          remember_missing=not recent)
        return parse_fo_udiff(raw) if raw else None

    def nifty500(self) -> pd.DataFrame | None:
        raw = self.cached("lists/ind_nifty500list.csv",
                          f"{ARCHIVE}/content/indices/ind_nifty500list.csv",
                          max_age_hours=24 * 7, remember_missing=False)
        if not raw:
            return None
        df = pd.read_csv(io.BytesIO(raw))
        df.columns = [c.strip() for c in df.columns]
        return df.rename(columns={"Symbol": "symbol", "Industry": "industry",
                                  "Company Name": "company", "Series": "series"})

    def price_bands(self) -> pd.DataFrame | None:
        raw = self.cached("lists/sec_list.csv", f"{ARCHIVE}/content/equities/sec_list.csv",
                          max_age_hours=20, remember_missing=False)
        return parse_price_bands(raw) if raw else None

    def todays_deals(self, kind: str) -> pd.DataFrame | None:
        """kind = 'bulk' or 'block'. Snapshots are stored per day so history builds up."""
        raw = self.get_bytes(f"{ARCHIVE}/content/equities/{kind}.csv")
        if not raw:
            return None
        df = parse_deals_csv(raw, kind)
        if df is not None and not df.empty:
            d = df["date"].max()
            out = self.cache / "deals" / f"{kind}_{d:%Y%m%d}.csv"
            out.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(out, index=False)
        return df

    # ------------------------------------------- best-effort session APIs
    def historical_deals(self, kind: str, start: date, end: date) -> pd.DataFrame | None:
        data = self.get_json(f"/api/historical/{kind}-deals?from={start:%d-%m-%Y}&to={end:%d-%m-%Y}")
        rows = data.get("data") if isinstance(data, dict) else None
        if not rows:
            return None
        df = pd.DataFrame(rows)
        m = {"BD_DT_DATE": "date", "BD_SYMBOL": "symbol", "BD_CLIENT_NAME": "client",
             "BD_BUY_SELL": "side", "BD_QTY_TRD": "qty", "BD_TP_WATP": "price"}
        df = df.rename(columns=m)
        if not {"date", "symbol", "client", "side", "qty"} <= set(df.columns):
            return None
        df["date"] = pd.to_datetime(df["date"], dayfirst=True, errors="coerce")
        df["qty"] = pd.to_numeric(df["qty"], errors="coerce")
        df["price"] = pd.to_numeric(df.get("price"), errors="coerce")
        df["side"] = df["side"].astype(str).str.upper().str.strip()
        df["kind"] = kind
        df["source"] = f"NSE historical {kind} deals API"
        return df[["date", "symbol", "client", "side", "qty", "price", "kind", "source"]]

    def insider_trades(self, start: date, end: date) -> pd.DataFrame | None:
        data = self.get_json(
            f"/api/corporates-pit?index=equities&from_date={start:%d-%m-%Y}&to_date={end:%d-%m-%Y}")
        rows = data.get("data") if isinstance(data, dict) else None
        if not rows:
            return None
        df = pd.DataFrame(rows)
        need = {"symbol", "personCategory", "tdpTransactionType"}
        if not need <= set(df.columns):
            return None
        out = pd.DataFrame({
            "symbol": df["symbol"],
            "person": df.get("acqName", ""),
            "category": df["personCategory"].astype(str),
            "txn": df["tdpTransactionType"].astype(str),
            "mode": df.get("acqMode", "").astype(str) if "acqMode" in df else "",
            "qty": pd.to_numeric(df.get("secAcq"), errors="coerce"),
            "value": pd.to_numeric(df.get("secVal"), errors="coerce"),
            "date": pd.to_datetime(df.get("date", df.get("acqtoDt")), dayfirst=True, errors="coerce"),
        })
        out["source"] = "NSE insider trading (PIT) disclosures"
        return out

    def surveillance_symbols(self) -> set[str] | None:
        """Symbols under ASM or GSM. None means the lists could not be read."""
        found: set[str] = set()
        ok = False
        for path in ("/api/reportASM", "/api/reportGSM"):
            data = self.get_json(path)
            if data is None:
                continue
            ok = True
            found |= set(_collect_key(data, "symbol"))
        return found if ok else None

    def event_calendar(self) -> pd.DataFrame | None:
        data = self.get_json("/api/event-calendar")
        if not isinstance(data, list) or not data:
            return None
        df = pd.DataFrame(data)
        if "symbol" not in df or "date" not in df:
            return None
        df["date"] = pd.to_datetime(df["date"], dayfirst=True, errors="coerce")
        df["purpose"] = df.get("purpose", "").astype(str)
        return df[["symbol", "date", "purpose"]]

    def pledge_data(self) -> pd.DataFrame | None:
        data = self.get_json("/api/corporate-pledgedata?index=equities")
        rows = data.get("data") if isinstance(data, dict) else None
        if not rows:
            return None
        df = pd.DataFrame(rows)
        sym = _first_col(df, ["symbol"])
        pct = _first_col(df, ["percSharesPledged", "per3"])   # pledged shares as % of promoter holding
        if not sym or not pct:
            return None
        return pd.DataFrame({"symbol": df[sym], "pledge_pct": pd.to_numeric(df[pct], errors="coerce")})

    def fii_dii(self) -> pd.DataFrame | None:
        data = self.get_json("/api/fiidiiTradeReact")
        if not isinstance(data, list) or not data:
            return None
        return pd.DataFrame(data)


# ---------------------------------------------------------------- parsers
def _first_col(df: pd.DataFrame, names: list[str]) -> str | None:
    lower = {c.lower().strip(): c for c in df.columns}
    for n in names:
        if n.lower() in lower:
            return lower[n.lower()]
    return None


def _collect_key(obj, key: str):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key and isinstance(v, str):
                yield v.strip()
            else:
                yield from _collect_key(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from _collect_key(v, key)


def parse_price_bands(raw: bytes) -> pd.DataFrame | None:
    df = pd.read_csv(io.BytesIO(raw))
    df.columns = [c.strip().lower() for c in df.columns]
    sym = _first_col(df, ["symbol"])
    band = _first_col(df, ["band", "price band"])
    if not sym or not band:
        return None
    ser = _first_col(df, ["series"])
    if ser:
        df = df[df[ser].astype(str).str.strip().isin(["EQ", "BE", "BZ"])]
        # prefer the EQ row when a symbol appears in several series
        df = df.assign(_o=(df[ser].astype(str).str.strip() != "EQ")).sort_values("_o")
    out = pd.DataFrame({"symbol": df[sym].astype(str).str.strip(),
                        "band": pd.to_numeric(df[band], errors="coerce")})
    return out.dropna().drop_duplicates("symbol")


def parse_bhavdata_full(raw: bytes) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(raw), skipinitialspace=True, dtype=str)
    df.columns = [c.strip().upper() for c in df.columns]
    for c in df.columns:
        df[c] = df[c].str.strip()
    out = pd.DataFrame({
        "symbol": df["SYMBOL"],
        "series": df["SERIES"],
        "date": pd.to_datetime(df["DATE1"], format="%d-%b-%Y", errors="coerce"),
        "prev_close": pd.to_numeric(df["PREV_CLOSE"], errors="coerce"),
        "open": pd.to_numeric(df["OPEN_PRICE"], errors="coerce"),
        "high": pd.to_numeric(df["HIGH_PRICE"], errors="coerce"),
        "low": pd.to_numeric(df["LOW_PRICE"], errors="coerce"),
        "close": pd.to_numeric(df["CLOSE_PRICE"], errors="coerce"),
        "vwap": pd.to_numeric(df["AVG_PRICE"], errors="coerce"),
        "volume": pd.to_numeric(df["TTL_TRD_QNTY"], errors="coerce"),
        "turnover_lacs": pd.to_numeric(df["TURNOVER_LACS"], errors="coerce"),
        "trades": pd.to_numeric(df.get("NO_OF_TRADES"), errors="coerce"),
        # '-' for series without delivery (e.g. some SME / T2T rows)
        "deliv_qty": pd.to_numeric(df["DELIV_QTY"], errors="coerce"),
        "deliv_pct": pd.to_numeric(df["DELIV_PER"], errors="coerce"),
    })
    return out.dropna(subset=["date", "close"])


def parse_index_close(raw: bytes) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(raw), skipinitialspace=True)
    df.columns = [c.strip() for c in df.columns]
    out = pd.DataFrame({
        "index": df["Index Name"].astype(str).str.strip(),
        "date": pd.to_datetime(df["Index Date"], dayfirst=True, errors="coerce"),
        "open": pd.to_numeric(df["Open Index Value"], errors="coerce"),
        "high": pd.to_numeric(df["High Index Value"], errors="coerce"),
        "low": pd.to_numeric(df["Low Index Value"], errors="coerce"),
        "close": pd.to_numeric(df["Closing Index Value"], errors="coerce"),
    })
    return out.dropna(subset=["date", "close"])


def parse_fo_udiff(raw: bytes) -> pd.DataFrame:
    """Stock futures only, summed over expiries: OI per symbol per day, plus near-month premium."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        name = [n for n in z.namelist() if n.lower().endswith(".csv")][0]
        df = pd.read_csv(z.open(name), low_memory=False)
    df.columns = [c.strip() for c in df.columns]
    fut = df[df["FinInstrmTp"].astype(str).str.strip() == "STF"].copy()
    if fut.empty:
        return pd.DataFrame(columns=["symbol", "date", "fut_oi", "fut_oi_chg", "fut_close", "spot", "premium_pct"])
    fut["date"] = pd.to_datetime(fut["TradDt"], errors="coerce")
    fut["XpryDt"] = pd.to_datetime(fut["XpryDt"], errors="coerce")
    for c in ("OpnIntrst", "ChngInOpnIntrst", "ClsPric", "UndrlygPric"):
        fut[c] = pd.to_numeric(fut[c], errors="coerce")
    agg = fut.groupby(["TckrSymb", "date"]).agg(fut_oi=("OpnIntrst", "sum"),
                                                 fut_oi_chg=("ChngInOpnIntrst", "sum")).reset_index()
    near = fut.sort_values("XpryDt").groupby("TckrSymb").first().reset_index()
    near["premium_pct"] = (near["ClsPric"] / near["UndrlygPric"] - 1) * 100
    agg = agg.merge(near[["TckrSymb", "ClsPric", "UndrlygPric", "premium_pct"]], on="TckrSymb", how="left")
    return agg.rename(columns={"TckrSymb": "symbol", "ClsPric": "fut_close", "UndrlygPric": "spot"})


def parse_deals_csv(raw: bytes, kind: str) -> pd.DataFrame | None:
    df = pd.read_csv(io.BytesIO(raw), skipinitialspace=True)
    df.columns = [c.strip() for c in df.columns]
    c_date = _first_col(df, ["Date"])
    c_sym = _first_col(df, ["Symbol"])
    c_client = _first_col(df, ["Client Name"])
    c_side = _first_col(df, ["Buy/Sell", "Buy / Sell"])
    c_qty = _first_col(df, ["Quantity Traded", "Quantity"])
    c_px = _first_col(df, ["Trade Price / Wght. Avg. Price", "Trade Price/Wght. Avg. Price",
                           "Trade Price", "Price"])
    if not all([c_date, c_sym, c_client, c_side, c_qty]):
        log.warning("Unexpected %s deals columns: %s", kind, list(df.columns))
        return None
    out = pd.DataFrame({
        "date": pd.to_datetime(df[c_date], dayfirst=True, errors="coerce"),
        "symbol": df[c_sym].astype(str).str.strip(),
        "client": df[c_client].astype(str).str.strip(),
        "side": df[c_side].astype(str).str.upper().str.strip(),
        "qty": pd.to_numeric(df[c_qty].astype(str).str.replace(",", ""), errors="coerce"),
        "price": pd.to_numeric(df[c_px].astype(str).str.replace(",", ""), errors="coerce") if c_px else None,
    })
    out["kind"] = kind
    out["source"] = f"NSE {kind}.csv (daily archive)"
    return out.dropna(subset=["date", "symbol"])


def load_cached_deals(cache_dir: Path) -> pd.DataFrame:
    files = sorted((Path(cache_dir) / "deals").glob("*.csv"))
    if not files:
        return pd.DataFrame(columns=["date", "symbol", "client", "side", "qty", "price", "kind", "source"])
    df = pd.concat([pd.read_csv(f, parse_dates=["date"]) for f in files], ignore_index=True)
    return df.drop_duplicates(["date", "symbol", "client", "side", "qty", "kind"])


def trading_days_back(n: int, end: date | None = None) -> list[date]:
    """Weekdays going back from `end` (holidays are discovered as missing files)."""
    end = end or date.today()
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return sorted(days)


def now_ist() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)
