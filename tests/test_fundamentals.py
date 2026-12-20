from smart_money import fundamentals as fm


def _f(q, kind, sales, profit, eps):
    return {"gfrQuaterEnded": q, "gfrConsolidated": kind, "gfrTotalIncome": str(sales),
            "gfrNetProLoss": str(profit), "gfrErnPerShare": str(eps), "gfSystym": "01-Jan-2026 10:00"}


QS = ["30 Sep 2026", "30 Jun 2026", "31 Mar 2026", "31 Dec 2025", "30 Sep 2025", "30 Jun 2025", "31 Mar 2025", "31 Dec 2024"]


def _raw(sym, sales0, growth, pe_ind="Edible Oil"):
    fl = []
    for i, q in enumerate(QS):
        f = (1 + growth) ** (-(i // 4))
        fl.append(_f(q, "Consolidated", int(sales0 * f), int(sales0 * 0.15 * f), round(4 * f, 2)))
        fl.append(_f(q, "Standalone", 1, 1, 0.1))
    return {"sec": {"pdSymbolPe": "50", "sector": "FMCG", "basicIndustry": pe_ind},
            "trade": {"issuedSize": 1_000_000_000}, "filings": fl, "fetched": "2026-12-20T10:00:00"}


def test_build_and_checks():
    raw = {"AAA": _raw("AAA", 300000, 0.25), "BBB": _raw("BBB", 300000, 0.0), "CCC": _raw("CCC", 300000, 0.1)}
    last = {"AAA": {"close": 400.0}, "BBB": {"close": 800.0}, "CCC": {"close": 500.0}}
    items = fm.build(raw, last)
    a = items["AAA"]
    assert a["basis"] == "consolidated" and a["quarter"] == "Sep 2026"
    assert a["sales_cr"] == 3000 and round(a["sales_yoy"]) == 25 and round(a["profit_yoy"]) == 25
    assert a["eps_ttm"] == 16.0 and round(a["pe"]) == 25
    assert a["peer_pe"] == 31.2 and a["peer_n"] == 3
    assert a["fund_label"] == "Strong", a["fund_checks"]
    assert items["BBB"]["fund_label"] in ("Fair", "Weak")
    assert a["mcap_cr"] == 40000


def test_demand():
    d = fm.demand({"deliv_pct": 70, "deliv_avg_pct": 50, "deliv_qty5": 300, "deliv_qty20": 200, "rvol": 2.0,
                   "updown_vol_ratio": 1.5, "close": 105, "ema20": 100})
    assert d["demand_label"] == "Strong" and d["demand_pass"] == 5
    w = fm.demand({"deliv_pct": 30, "deliv_avg_pct": 50, "rvol": 0.6, "updown_vol_ratio": 0.7, "close": 95, "ema20": 100})
    assert w["demand_label"] == "Weak"
