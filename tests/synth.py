"""Synthetic NSE-format files for offline tests (no network needed).

Creates files in exactly the layouts the real archives use, including a few
stocks with planted patterns: ACCUM (quiet accumulation then breakout),
TRAPCO (spike without delivery), DISTCO (distribution), plus random stocks.
"""
from __future__ import annotations

import io
import zipfile
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

INDUSTRIES = ["Information Technology", "Financial Services", "Healthcare", "Capital Goods",
              "Automobile and Auto Components", "Fast Moving Consumer Goods"]


def weekdays(n: int, end: date) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def make_dataset(root: Path, n_days: int = 320, n_random: int = 60, end: date | None = None, seed: int = 7):
    rng = np.random.default_rng(seed)
    end = end or date(2026, 12, 17)
    days = weekdays(n_days, end)
    nse = root / "data" / "nse"
    for sub in ("bhav", "indices", "fo", "lists", "deals", "extras"):
        (nse / sub).mkdir(parents=True, exist_ok=True)

    syms = [f"STK{i:03d}" for i in range(n_random)] + ["ACCUM", "TRAPCO", "DISTCO"]
    ind = {s: INDUSTRIES[i % len(INDUSTRIES)] for i, s in enumerate(syms)}
    ind["ACCUM"] = "Capital Goods"
    T = len(days)
    prices, vols, delivs = {}, {}, {}
    market = np.cumsum(rng.normal(0.0004, 0.009, T))
    for s in syms:
        base = rng.uniform(150, 2500)
        r = rng.normal(0.0003, 0.017, T) + np.diff(np.r_[0, market]) * 0.8
        p = base * np.exp(np.cumsum(r))
        v = rng.lognormal(np.log(rng.uniform(3e5, 3e6)), 0.35, T)
        dp = np.clip(rng.normal(rng.uniform(30, 55), 7, T), 5, 95)
        prices[s], vols[s], delivs[s] = p, v, dp
    # ACCUM: flat tight base for 40 days with rising delivery and up-day volume, breakout on last day
    p = prices["ACCUM"]
    p[:] = p * 0.0 + np.linspace(400, 600, T) * np.exp(rng.normal(0, 0.01, T))
    lvl = p[T - 60] * 1.08
    for k in range(T - 45, T - 1):
        p[k] = lvl * (1 + 0.025 * np.sin(k / 3.0) + 0.0008 * (k - (T - 45)))
    p[T - 1] = p[T - 45:T - 1].max() * 1.025
    v = vols["ACCUM"]
    vbase = np.median(v)
    for k in range(T - 45, T - 1):
        v[k] = vbase * (1.4 if p[k] > p[k - 1] else 0.6)
        delivs["ACCUM"][k] = 55 + (k - (T - 45)) * 0.4
    v[T - 1] = vbase * 3.5
    delivs["ACCUM"][T - 1] = 72
    # TRAPCO: +15% spike on 6x volume with low delivery
    prices["TRAPCO"][T - 1] = prices["TRAPCO"][T - 2] * 1.15
    vols["TRAPCO"][T - 1] = np.median(vols["TRAPCO"]) * 6
    delivs["TRAPCO"][T - 1] = 12
    # DISTCO: steady decline with heavy down-day volume
    for k in range(T - 30, T):
        prices["DISTCO"][k] = prices["DISTCO"][k - 1] * (0.992 if k % 3 else 1.004)
        vols["DISTCO"][k] = np.median(vols["DISTCO"]) * (1.8 if k % 3 else 0.5)

    for t, d in enumerate(days):
        rows = []
        for s in syms:
            c = prices[s][t]
            pc = prices[s][t - 1] if t else c
            o = pc * (1 + rng.normal(0, 0.004))
            hi = max(o, c) * (1 + abs(rng.normal(0, 0.006)))
            lo = min(o, c) * (1 - abs(rng.normal(0, 0.006)))
            if s == "ACCUM" and t == T - 1:
                hi = c * 1.003
            vol = int(vols[s][t])
            dq = int(vol * delivs[s][t] / 100)
            vwap = (hi + lo + c) / 3
            rows.append([s, "EQ", d.strftime("%d-%b-%Y"), f"{pc:.2f}", f"{o:.2f}", f"{hi:.2f}", f"{lo:.2f}",
                         f"{c:.2f}", f"{c:.2f}", f"{vwap:.2f}", vol, f"{vol * vwap / 1e5:.2f}", 1000, dq,
                         f"{delivs[s][t]:.2f}"])
        rows.append(["TTOCO", "BE", d.strftime("%d-%b-%Y"), "100", "100", "101", "99", "100", "100", "100",
                     500000, "500", 50, "-", "-"])
        hdr = ["SYMBOL", " SERIES", " DATE1", " PREV_CLOSE", " OPEN_PRICE", " HIGH_PRICE", " LOW_PRICE",
               " LAST_PRICE", " CLOSE_PRICE", " AVG_PRICE", " TTL_TRD_QNTY", " TURNOVER_LACS",
               " NO_OF_TRADES", " DELIV_QTY", " DELIV_PER"]
        buf = io.StringIO()
        buf.write(",".join(hdr) + "\n")
        for r in rows:
            buf.write(", ".join(str(x) for x in r) + "\n")
        (nse / "bhav" / f"sec_bhavdata_full_{d:%d%m%Y}.csv").write_text(buf.getvalue())
        nv = 22000 * np.exp(market[t])
        idx = pd.DataFrame({
            "Index Name": ["Nifty 50", "Nifty IT"], "Index Date": [d.strftime("%d-%m-%Y")] * 2,
            "Open Index Value": [nv, nv / 2], "High Index Value": [nv * 1.004, nv / 2 * 1.004],
            "Low Index Value": [nv * 0.996, nv / 2 * 0.996], "Closing Index Value": [nv, nv / 2],
            "Points Change": [0, 0], "Change(%)": [0, 0], "Volume": [0, 0], "Turnover (Rs. Cr.)": [0, 0],
            "P/E": [0, 0], "P/B": [0, 0], "Div Yield": [0, 0]})
        idx.to_csv(nse / "indices" / f"ind_close_all_{d:%d%m%Y}.csv", index=False)
        if t >= T - 25:
            fo_rows = []
            for s in ("ACCUM", "STK001", "DISTCO"):
                oi = 1e6 * (1 + 0.02 * (t - (T - 25)) * (1 if s != "DISTCO" else 1.5))
                fo_rows.append({"TradDt": d.isoformat(), "BizDt": d.isoformat(), "Sgmt": "FO", "Src": "NSE",
                                "FinInstrmTp": "STF", "FinInstrmId": 1, "ISIN": "", "TckrSymb": s, "SctySrs": "",
                                "XpryDt": (end + timedelta(days=12)).isoformat(), "FininstrmActlXpryDt": "",
                                "StrkPric": "", "OptnTp": "", "FinInstrmNm": s, "OpnPric": 0, "HghPric": 0,
                                "LwPric": 0, "ClsPric": prices[s][t] * 1.004, "LastPric": 0, "PrvsClsgPric": 0,
                                "UndrlygPric": prices[s][t], "SttlmPric": 0, "OpnIntrst": oi,
                                "ChngInOpnIntrst": 2e4, "TtlTradgVol": 1, "TtlTrfVal": 1})
            fo_rows.append({**fo_rows[0], "FinInstrmTp": "IDF", "TckrSymb": "NIFTY"})
            csv = pd.DataFrame(fo_rows).to_csv(index=False)
            zb = io.BytesIO()
            with zipfile.ZipFile(zb, "w") as z:
                z.writestr(f"BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv", csv)
            (nse / "fo" / f"BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip").write_bytes(zb.getvalue())

    lst = pd.DataFrame({"Company Name": [f"{s} Ltd" for s in syms], "Industry": [ind[s] for s in syms],
                        "Symbol": syms, "Series": "EQ", "ISIN Code": "X"})
    lst.to_csv(nse / "lists" / "ind_nifty500list.csv", index=False)
    pd.DataFrame({"Symbol": syms, "Series": "EQ", "Security Name": syms,
                  "Band": [20] * (len(syms) - 1) + [5], "Remarks": ""}).to_csv(nse / "lists" / "sec_list.csv", index=False)
    deals = pd.DataFrame({
        "date": [pd.Timestamp(days[-5]), pd.Timestamp(days[-3])], "symbol": ["ACCUM", "STK002"],
        "client": ["XYZ MUTUAL FUND A/C SMALL CAP", "RAJESH KUMAR"], "side": ["BUY", "SELL"],
        "qty": [1500000, 400000], "price": [prices["ACCUM"][-5], prices["STK002"][-3]],
        "kind": ["bulk", "bulk"], "source": ["NSE bulk.csv (daily archive)"] * 2})
    deals.to_csv(nse / "deals" / f"bulk_{days[-1]:%Y%m%d}.csv", index=False)
    return days, syms
