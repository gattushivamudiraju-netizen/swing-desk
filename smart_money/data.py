"""Download everything the evening scan needs and load it back from the local cache."""
from __future__ import annotations

import json
import logging
import pickle
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from .config import Settings
from .nse import (NSEClient, load_cached_deals, now_ist, parse_bhavdata_full,
                  parse_fo_udiff, parse_index_close, trading_days_back, MISSING_MARK)

log = logging.getLogger(__name__)


def nse_client(settings: Settings) -> NSEClient:
    return NSEClient(settings.data_dir / "nse")


def fetch(settings: Settings, days: int = 300, with_fo: bool = True, fo_days: int = 30,
          end: date | None = None, progress=print) -> dict:
    """Download (or reuse cached) NSE data. Returns a status dict of what worked."""
    nse = nse_client(settings)
    end = end or _last_publishable_day()
    status: dict = {"fetched_at_ist": now_ist().isoformat(timespec="seconds"), "end": str(end)}

    dates = trading_days_back(days, end)[::-1]   # newest first: if NSE starts refusing older files, the recent ones are already in
    got = 0
    for i, d in enumerate(dates, 1):
        if nse.bhavdata_full(d) is not None:
            got += 1
        nse.index_close(d)
        if i % 25 == 0 or i == len(dates):
            progress(f"  bhavcopy {i}/{len(dates)} days checked, {got} trading days found")
        if nse.unreachable:
            progress("  NSE is not reachable - stopping. Cached data (if any) will still be used.")
            break
    status["bhavcopy_days"] = got
    status["nse_reachable"] = not nse.unreachable

    if with_fo:
        fo_got = 0
        for d in trading_days_back(fo_days, end):
            if nse.fo_bhavcopy(d) is not None:
                fo_got += 1
        status["fo_days"] = fo_got
        progress(f"  F&O bhavcopy: {fo_got} days")

    status["nifty500"] = nse.nifty500() is not None
    status["price_bands"] = nse.price_bands() is not None

    for kind in ("bulk", "block"):
        df = nse.todays_deals(kind)
        status[f"{kind}_today"] = df is not None
    # best-effort session APIs (often blocked for scripts)
    extras_dir = settings.data_dir / "nse" / "extras"
    extras_dir.mkdir(parents=True, exist_ok=True)
    start90 = end - timedelta(days=90)
    for kind in ("bulk", "block"):
        df = nse.historical_deals(kind, end - timedelta(days=settings["scan"]["bulk_deal_days"] + 5), end)
        status[f"{kind}_history_api"] = df is not None
        if df is not None:
            for d, part in df.groupby(df["date"].dt.date):
                part.to_csv(settings.data_dir / "nse" / "deals" / f"{kind}_{d:%Y%m%d}.csv", index=False)
    jobs = {
        "insider": lambda: nse.insider_trades(start90, end),
        "events": nse.event_calendar,
        "pledge": nse.pledge_data,
        "fii_dii": nse.fii_dii,
    }
    for name, job in jobs.items():
        try:
            df = job()
        except Exception as exc:  # noqa: BLE001 - never let a best-effort source stop the run
            log.warning("%s failed: %s", name, exc)
            df = None
        status[name] = df is not None
        if df is not None:
            df.to_csv(extras_dir / f"{name}.csv", index=False)
    surv = nse.surveillance_symbols()
    status["asm_gsm"] = surv is not None
    if surv is not None:
        (extras_dir / "asm_gsm.json").write_text(json.dumps(sorted(surv)))
    (settings.data_dir / "fetch_status.json").write_text(json.dumps(status, indent=2))
    return status


def _last_publishable_day() -> date:
    """NSE publishes bhavcopy around 6-7 PM IST. Before 7 PM use the previous weekday."""
    now = now_ist()
    d = now.date() if now.hour >= 19 else now.date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


# ------------------------------------------------------------------ loading
def _read_dir(folder: Path, pattern: str, parser, cache_file: Path) -> pd.DataFrame:
    files = sorted(p for p in folder.glob(pattern) if p.stat().st_size > len(MISSING_MARK))
    sig = [(p.name, p.stat().st_size) for p in files]
    if cache_file.exists():
        try:
            with cache_file.open("rb") as fh:
                cached_sig, df = pickle.load(fh)
            if cached_sig == sig:
                return df
        except Exception:  # noqa: BLE001 - corrupt cache, rebuild
            pass
    frames = []
    for p in files:
        raw = p.read_bytes()
        if raw == MISSING_MARK:
            continue
        try:
            frames.append(parser(raw))
        except Exception as exc:  # noqa: BLE001
            log.warning("Skipping unreadable %s: %s", p.name, exc)
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    with cache_file.open("wb") as fh:
        pickle.dump((sig, df), fh)
    return df


def load_price_panel(settings: Settings) -> pd.DataFrame:
    base = settings.data_dir / "nse"
    df = _read_dir(base / "bhav", "sec_bhavdata_full_*.csv", parse_bhavdata_full,
                   settings.data_dir / "panel_cache.pkl")
    if df.empty:
        return df
    return df.sort_values(["symbol", "date"]).drop_duplicates(["symbol", "series", "date"]).reset_index(drop=True)


def load_index_panel(settings: Settings) -> pd.DataFrame:
    base = settings.data_dir / "nse"
    df = _read_dir(base / "indices", "ind_close_all_*.csv", parse_index_close,
                   settings.data_dir / "index_cache.pkl")
    return df.sort_values(["index", "date"]).reset_index(drop=True) if not df.empty else df


def load_fo_panel(settings: Settings) -> pd.DataFrame:
    base = settings.data_dir / "nse"
    df = _read_dir(base / "fo", "BhavCopy_NSE_FO_*.zip", parse_fo_udiff,
                   settings.data_dir / "fo_cache.pkl")
    return df.sort_values(["symbol", "date"]).reset_index(drop=True) if not df.empty else df


def load_universe(settings: Settings) -> pd.DataFrame | None:
    path = settings.data_dir / "nse" / "lists" / "ind_nifty500list.csv"
    if not path.exists() or path.read_bytes() == MISSING_MARK:
        return None
    df = pd.read_csv(path)
    df.columns = [c.strip() for c in df.columns]
    return df.rename(columns={"Symbol": "symbol", "Industry": "industry",
                              "Company Name": "company"})[["symbol", "industry", "company"]]


def load_extras(settings: Settings) -> dict:
    """Everything optional. Missing items are simply absent (= DATA UNAVAILABLE)."""
    nse_dir = settings.data_dir / "nse"
    ex: dict = {}
    deals = load_cached_deals(nse_dir)
    ex["deals"] = deals if not deals.empty else None
    ed = nse_dir / "extras"
    for name in ("insider", "events", "pledge", "fii_dii"):
        p = ed / f"{name}.csv"
        if p.exists():
            df = pd.read_csv(p)
            if "date" in df:
                df["date"] = pd.to_datetime(df["date"], errors="coerce")
            ex[name] = df
    p = ed / "asm_gsm.json"
    ex["asm_gsm"] = set(json.loads(p.read_text())) if p.exists() else None
    bands = nse_dir / "lists" / "sec_list.csv"
    if bands.exists() and bands.read_bytes() != MISSING_MARK:
        from .nse import parse_price_bands
        ex["bands"] = parse_price_bands(bands.read_bytes())
    # your own files (see README: data/manual/*.csv)
    man = settings.data_dir / "manual"
    for name in ("shareholding", "mf_holdings", "fundamentals", "flags", "events", "pledge"):
        p = man / f"{name}.csv"
        if p.exists():
            df = pd.read_csv(p)
            df.columns = [c.strip().lower() for c in df.columns]
            if "date" in df:
                df["date"] = pd.to_datetime(df["date"], errors="coerce")
            key = f"manual_{name}"
            ex[key] = df
    st = settings.data_dir / "fetch_status.json"
    ex["status"] = json.loads(st.read_text()) if st.exists() else {}
    return ex
