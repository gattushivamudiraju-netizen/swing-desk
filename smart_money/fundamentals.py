"""Fundamentals (P/E, sales and profit growth) from NSE, and a demand read from the price/volume data.

NSE data used (free, the same pages nseindia.com shows for a stock):
  * getSymbolData        - P/E, sector, industry, issued shares, delivery %
  * getIntegratedFilingData - the last quarterly results (total income, net profit, EPS)
Results are cached for a week per stock, because they change only once a quarter.
Money figures from NSE are in Rs lakh; the site shows Rs crore.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from statistics import median

log = logging.getLogger(__name__)

QUOTE = "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData&marketType=N&series=EQ&symbol="
FILINGS = "/api/NextApi/apiClient/GetQuoteApi?functionName=getIntegratedFilingData&symbol="


def _safe(sym: str) -> str:
    return "".join(ch for ch in sym if ch.isalnum() or ch in "-_&")


def _num(x):
    try:
        if x is None or str(x).strip() in ("", "-", "null"):
            return None
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def fetch(symbols: list[str], cache_dir: Path, client, max_new: int = 160, max_age_days: float = 7,
          progress=None) -> dict:
    """Refresh up to `max_new` stale stocks from NSE, then return the cached raw data for all symbols."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    stale = []
    for s in symbols:
        f = cache_dir / f"{_safe(s)}.json"
        if not f.exists() or now - f.stat().st_mtime > max_age_days * 86400:
            stale.append(s)
    # oldest first, so every stock gets its turn
    stale.sort(key=lambda s: (cache_dir / f"{_safe(s)}.json").stat().st_mtime if (cache_dir / f"{_safe(s)}.json").exists() else 0)
    done, fails = 0, 0
    for s in stale[:max_new]:
        if client.unreachable or fails >= 6 and done == 0:
            break
        q = client.get_json(QUOTE + urllib.parse.quote(s, safe=""))
        fl = client.get_json(FILINGS + urllib.parse.quote(s, safe=""))
        eq = (q or {}).get("equityResponse") if isinstance(q, dict) else None
        if not eq and not isinstance(fl, list):
            fails += 1
            continue
        e = eq[0] if eq else {}
        keep = {
            "sec": {k: (e.get("secInfo") or {}).get(k) for k in ("pdSymbolPe", "sector", "basicIndustry", "industry", "macro")},
            "trade": {k: (e.get("tradeInfo") or {}).get(k) for k in ("issuedSize", "totalMarketCap", "faceValue")},
            "filings": fl if isinstance(fl, list) else [],
            "fetched": datetime.now().isoformat(timespec="seconds"),
        }
        (cache_dir / f"{_safe(s)}.json").write_text(json.dumps(keep), encoding="utf-8")
        done += 1
    if progress:
        progress(f"Fundamentals refreshed from NSE for {done} stocks ({max(len(stale) - done, 0)} still to refresh)")
    out = {}
    for s in symbols:
        f = cache_dir / f"{_safe(s)}.json"
        if f.exists():
            try:
                out[s] = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                pass
    return out


def _quarters(filings: list) -> list[dict]:
    """One row per quarter, newest first, consolidated figures where the company files them."""
    rows: dict[tuple, dict] = {}
    for x in filings:
        try:
            q = datetime.strptime(str(x.get("gfrQuaterEnded", "")).strip(), "%d %b %Y").date()
        except ValueError:
            continue
        kind = "C" if str(x.get("gfrConsolidated", "")).lower().startswith("consol") else "S"
        stamp = str(x.get("gfSystym") or "")
        key = (q, kind)
        if key in rows and rows[key]["stamp"] >= stamp:
            continue
        rows[key] = {"q": q, "kind": kind, "stamp": stamp, "sales": _num(x.get("gfrTotalIncome")),
                     "profit": _num(x.get("gfrNetProLoss")), "eps": _num(x.get("gfrErnPerShare"))}
    if not rows:
        return []
    latest = max(q for q, _ in rows)
    kind = "C" if (latest, "C") in rows else "S"
    return sorted((r for (q, k), r in rows.items() if k == kind), key=lambda r: r["q"], reverse=True)


def _yoy(rows: list[dict], field: str):
    if not rows:
        return None
    cur = rows[0]
    prev = next((r for r in rows[1:] if r["q"].year == cur["q"].year - 1 and r["q"].month == cur["q"].month), None)
    if not prev or cur[field] is None or prev[field] is None or prev[field] <= 0:
        return None
    return (cur[field] / prev[field] - 1) * 100


def _ttm(rows: list[dict], start: int):
    part = rows[start:start + 4]
    if len(part) < 4 or any(r["eps"] is None for r in part):
        return None
    # four quarters in a row (about 3 months apart)
    for a, b in zip(part, part[1:]):
        if not 80 <= (a["q"] - b["q"]).days <= 100:
            return None
    return sum(r["eps"] for r in part)


def build(raw: dict, last: dict) -> dict:
    """raw: fetch() result; last: {symbol: {"close":..,"deliv_pct":..,...}} from the latest scan."""
    items = {}
    for s, d in raw.items():
        rows = _quarters(d.get("filings") or [])
        px = (last.get(s) or {}).get("close")
        ttm, ttm_prev = _ttm(rows, 0), _ttm(rows, 4)
        pe = px / ttm if px and ttm and ttm > 0 else None
        nse_pe = _num((d.get("sec") or {}).get("pdSymbolPe"))
        if pe is None and nse_pe and nse_pe > 0:
            pe = nse_pe
        issued = _num((d.get("trade") or {}).get("issuedSize"))
        items[s] = {
            "sector": ((d.get("sec") or {}).get("sector") or "").strip() or None,
            "industry": ((d.get("sec") or {}).get("basicIndustry") or "").strip() or None,
            "mcap_cr": round(issued * px / 1e7) if issued and px else None,
            "pe": round(pe, 1) if pe else None,
            "pe_loss": bool(ttm is not None and ttm <= 0),
            "eps_ttm": round(ttm, 2) if ttm is not None else None,
            "eps_growth": round((ttm / ttm_prev - 1) * 100, 1) if ttm and ttm_prev and ttm_prev > 0 else None,
            "quarter": rows[0]["q"].strftime("%b %Y") if rows else None,
            "basis": ("consolidated" if rows[0]["kind"] == "C" else "standalone") if rows else None,
            "sales_cr": round(rows[0]["sales"] / 100) if rows and rows[0]["sales"] is not None else None,
            "profit_cr": round(rows[0]["profit"] / 100) if rows and rows[0]["profit"] is not None else None,
            "sales_yoy": round(_yoy(rows, "sales"), 1) if _yoy(rows, "sales") is not None else None,
            "profit_yoy": round(_yoy(rows, "profit"), 1) if _yoy(rows, "profit") is not None else None,
            "profitable4": all((r["profit"] or 0) > 0 for r in rows[:4]) if len(rows) >= 4 else None,
            "turned_profit": bool(len(rows) >= 5 and (rows[0]["profit"] or 0) > 0 and (rows[4]["profit"] or 0) <= 0),
            "fetched": (d.get("fetched") or "")[:10],
        }
    # peer P/E: median of stocks in the same industry (3 or more), else the same sector
    by_ind, by_sec = {}, {}
    for f in items.values():
        if f["pe"] and 0 < f["pe"] < 300:
            if f["industry"]:
                by_ind.setdefault(f["industry"], []).append(f["pe"])
            if f["sector"]:
                by_sec.setdefault(f["sector"], []).append(f["pe"])
    for f in items.values():
        peers, label = None, None
        if f["industry"] and len(by_ind.get(f["industry"], [])) >= 3:
            peers, label = by_ind[f["industry"]], f["industry"]
        elif f["sector"] and len(by_sec.get(f["sector"], [])) >= 3:
            peers, label = by_sec[f["sector"]], f["sector"]
        f["peer_pe"] = round(median(peers), 1) if peers else None
        f["peer_group"] = label
        f["peer_n"] = len(peers) if peers else 0
        f.update(_fund_checks(f))
    return items


def _fund_checks(f: dict) -> dict:
    checks = []

    def add(ok, text):
        if ok is not None:
            checks.append({"ok": bool(ok), "text": text})

    py, sy = f["profit_yoy"], f["sales_yoy"]
    if py is not None:
        add(py >= 10, f"Profit {py:+.0f}% vs a year ago")
    elif f["turned_profit"]:
        add(True, "Profit turned positive vs a year ago")
    add(sy >= 8 if sy is not None else None, f"Sales {sy:+.0f}% vs a year ago" if sy is not None else "")
    add(f["profitable4"], "Profit in each of the last 4 quarters" if f["profitable4"] else "A loss in the last 4 quarters")
    eg = f["eps_growth"]
    add(eg > 0 if eg is not None else None, f"Yearly EPS {eg:+.0f}% vs the year before" if eg is not None else "")
    pe, peer = f["pe"], f["peer_pe"]
    if f["pe_loss"]:
        add(False, "No P/E: loss over the last 4 quarters")
    elif pe:
        if peer:
            add(pe <= peer * 1.25, f"P/E {pe:.0f} vs {peer:.0f} for its peers")
        else:
            add(pe <= 40, f"P/E {pe:.0f}")
    passed = sum(c["ok"] for c in checks)
    if len(checks) < 3:
        label = "Not enough data"
    elif passed >= 4:
        label = "Strong"
    elif passed >= 2:
        label = "Fair"
    else:
        label = "Weak"
    return {"fund_label": label, "fund_checks": checks, "fund_pass": passed, "fund_total": len(checks)}


def demand(row: dict) -> dict:
    """Buying demand from the latest end-of-day data: delivery, volume, up vs down volume, trend."""
    checks = []

    def add(ok, text):
        if ok is not None:
            checks.append({"ok": bool(ok), "text": text})

    dp, da = row.get("deliv_pct"), row.get("deliv_avg_pct")
    if dp is not None and da:
        add(dp >= max(da * 1.15, 45), f"Delivery {dp:.0f}% vs its usual {da:.0f}%")
    d5, d20 = row.get("deliv_qty5"), row.get("deliv_qty20")
    if d5 and d20:
        add(d5 >= d20 * 1.2, f"Delivered shares last 5 days {d5 / d20:.1f}x the 20-day pace")
    rv = row.get("rvol")
    if rv is not None:
        add(rv >= 1.5, f"Volume {rv:.1f}x its average")
    ud = row.get("updown_vol_ratio")
    if ud is not None:
        add(ud >= 1.2, f"Up-day volume {ud:.1f}x down-day volume (20 days)")
    c, e = row.get("close"), row.get("ema20")
    if c and e:
        add(c > e, "Price above its 20-day average" if c > e else "Price below its 20-day average")
    passed = sum(x["ok"] for x in checks)
    n = len(checks)
    if n < 3:
        label = "Not enough data"
    elif passed >= max(3, n - 1):
        label = "Strong"
    elif passed >= 2:
        label = "Normal"
    else:
        label = "Weak"
    return {"demand_label": label, "demand_checks": checks, "demand_pass": passed, "demand_total": n,
            "deliv_pct": round(dp, 1) if dp is not None else None, "rvol": round(rv, 2) if rv is not None else None}
