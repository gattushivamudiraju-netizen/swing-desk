"""Write the evening report: CSV watchlists, a Markdown report and an HTML copy."""
from __future__ import annotations

import html
from pathlib import Path

import numpy as np
import pandas as pd

from . import scoring

NA = "DATA UNAVAILABLE"

DISCLAIMER = ("Research tool, not investment advice. Scores describe footprints in public exchange data; "
              "they cannot reveal who is buying or why. Confirmed = exchange disclosure; inferred = derived from "
              "price, volume and delivery. Check everything before you trade.")


def _fmt(v, nd=2, pct=False, na=NA):
    if v is None or (isinstance(v, float) and np.isnan(v)) or (not isinstance(v, (list, tuple, str)) and pd.isna(v)):
        return na
    if isinstance(v, (int, np.integer)):
        return f"{v:,}"
    if isinstance(v, (float, np.floating)):
        return f"{v:,.{nd}f}{'%' if pct else ''}"
    return str(v)


def stock_card(r: pd.Series, res: dict) -> str:
    ev = res["evidence"]
    sym = r["symbol"]
    d = res["as_of"]
    L = []
    L.append(f"### {sym} - {_fmt(r.get('company'), na=sym)}")
    L.append(f"**Verdict: {r['verdict']} | Smart Money Score {r['score']:.1f}/100** "
             f"(max reachable with available data: {r['score_max_available']:.0f})")
    L.append("")
    L.append(f"- Price: Rs {_fmt(r['close'])} ({_fmt(r['chg_pct'], pct=True)}) - end-of-day close, NSE bhavcopy {d:%d-%b-%Y}")
    L.append(f"- Sector: {_fmt(r.get('industry'))} | Market cap: {NA}")
    L.append(f"- Relative volume: {_fmt(r['rvol'])}x vs 20-day average of {_fmt(r['vol_avg'], 0)} shares")
    L.append(f"- Delivery: {_fmt(r['deliv_pct'], 1, True)} today vs {_fmt(r['deliv_avg_pct'], 1, True)} 10-day average")
    L.append(f"- VWAP: close {'above' if r['close'] >= r['vwap'] else 'below'} day VWAP {_fmt(r['vwap'])}"
             if pd.notna(r.get("vwap")) else f"- VWAP: {NA}")
    L.append(f"- Trend: 20 EMA {_fmt(r['ema20'])}, 50 EMA {_fmt(r['ema50'])}, 200 DMA {_fmt(r['sma200'])}, "
             f"RSI {_fmt(r['rsi14'], 1)}, {_fmt(r['ext_above_sma20_pct'], 1, True)} vs 20 DMA")
    L.append(f"- Relative strength 20d: vs Nifty {_fmt(r['rs20'], 1, True)}, vs sector {_fmt(r['stock_vs_sector20'], 1, True)}")
    fo = r.get("fo_signal")
    L.append(f"- F&O: {fo} (futures OI {_fmt(r.get('oi_chg_pct'), 1, True)})" if isinstance(fo, str)
             else "- F&O: not an F&O stock or OI DATA UNAVAILABLE")
    # confirmed evidence
    conf = []
    de = ev["deals"].get(sym)
    if de:
        conf += de["lines"]
    ins = ev["insider"].get(sym)
    if ins:
        conf += ins["lines"]
    for key in ("shareholding", "mf"):
        h = ev[key].get(sym)
        if h:
            conf.append(h["line"])
    L.append("- Confirmed institutional evidence (exchange disclosures):")
    if conf:
        L += [f"    - {c}" for c in conf]
    else:
        parts = []
        parts.append("no bulk/block deals in window" if ev["deals_available"] else "bulk/block deals " + NA)
        parts.append("no promoter trades in window" if ev["insider_available"] else "insider trades " + NA)
        L.append(f"    - {'; '.join(parts)}")
    # inferred
    strong, weak, miss = [], [], []
    for name, label in scoring.SIGNAL_LABELS.items():
        v = r.get(f"sig_{name}")
        if v is None:
            continue
        if pd.isna(v):
            miss.append(label)
        elif v >= 0.75:
            strong.append(label)
        elif v == 0:
            weak.append(label)
    L.append(f"- Accumulation evidence (inferred): {', '.join(strong) if strong else 'none strong'}")
    if miss:
        L.append(f"- {NA} (no points given): {', '.join(miss)}")
    pts = ", ".join(f"{c.replace('_', ' ')} {r[f'pts_{c}']:.1f}" for c in scoring.CATEGORIES if f"pts_{c}" in r)
    L.append(f"- Score breakdown: {pts}")
    L.append(f"- Support {_fmt(r.get('support'))} | Resistance {_fmt(r.get('resistance'))}")
    if r.get("plan_allowed"):
        z = r["entry_zone"]
        L.append(f"- **Trade plan:** entry zone {z[0]} - {z[1]} (trigger {r['trigger']}), stop-loss {r['stop']} "
                 f"({r['risk_pct']}% risk), T1 {r['t1']} [{r['t1_source']}], T2 {r['t2']}, reward:risk 1:{r['rr']}")
        L.append(f"- Position for 1% risk: {r['qty']} shares (~Rs {r['position_value']:,.0f}, risk Rs {r['risk_amount']:,.0f})")
    else:
        why = r.get("plan_note") or ""
        if r["score"] < res["plan_min"]:
            why = f"score below {res['plan_min']:g}" + (f"; {why}" if why else "")
        L.append(f"- Trade plan: withheld ({why or 'verdict not accumulation'}). Watch only.")
    fails = list(r["red_flags"])
    if weak:
        fails.append("Weak or absent: " + ", ".join(weak[:6]))
    if res["regime_label"] in ("RISK-OFF", "CAUTION"):
        fails.append(f"Market regime is {res['regime_label']}")
    L.append("- Reasons the trade could fail: " + ("; ".join(fails) if fails else "breakout fails and price falls back into the base"))
    L.append(f"- Data quality: {r['score_max_available']:.0f}/100 of the model had data "
             f"({'good' if r['score_max_available'] >= 80 else 'partial' if r['score_max_available'] >= 60 else 'thin'}); "
             f"price/volume/delivery are end-of-day {d:%d-%b-%Y}")
    L.append("")
    return "\n".join(L)


def write_reports(settings, res: dict) -> dict:
    d = res["as_of"]
    folder = Path(settings.reports_dir) / f"{d:%Y-%m-%d}"
    folder.mkdir(parents=True, exist_ok=True)
    res["plan_min"] = float(settings["scan"]["plan_min_score"])
    cols = ["symbol", "company", "industry", "verdict", "score", "score_max_available", "close", "chg_pct",
            "rvol", "deliv_pct", "deliv_avg_pct", "rs20", "fo_signal", "resistance", "trigger", "stop",
            "t1", "t2", "rr", "qty", "plan_allowed", "plan_note", "red_flags"] + \
        [f"pts_{c}" for c in scoring.CATEGORIES]
    paths = {}
    for key in ("A", "B", "C"):
        p = folder / f"watchlist_{key}.csv"
        res[key].reindex(columns=cols).to_csv(p, index=False)
        paths[key] = p
    allp = folder / "all_scores.csv"
    res["scored"].sort_values("score", ascending=False).reindex(columns=cols).to_csv(allp, index=False)
    paths["all"] = allp

    reg = res["regime"]
    st = res["extras"].get("status", {})
    L = [f"# Smart money scan - {d:%d %b %Y}", "", f"_{DISCLAIMER}_", ""]
    L.append(f"Generated {res['generated_ist']:%d-%b-%Y %H:%M} IST from end-of-day data for {d:%d-%b-%Y}. "
             f"Universe: {res['info'].get('universe', '')}. Liquid stocks scored: {len(res['scored'])}; "
             f"left out as illiquid: {len(res['illiquid'])}.")
    L.append("")
    L.append("## Market regime")
    if reg is not None:
        L.append(f"**{res['regime_label']}** - Nifty 50 {_fmt(reg.get('nifty'))} vs 50 DMA {_fmt(reg.get('nifty_sma50'))}; "
                 f"breadth {_fmt(reg.get('breadth_pct'), 1, True)} of stocks above their 50 DMA.")
    else:
        L.append(f"Regime {NA}")
    fii = res["extras"].get("fii_dii")
    if fii is not None and len(fii):
        L.append("")
        L.append("FII/DII cash market (whole market, NOT stock-specific): " +
                 "; ".join(f"{r.get('category', '')} net {r.get('netValue', '')} cr ({r.get('date', '')})"
                           for r in fii.to_dict("records")[:2]))
    L.append("")
    L.append("## Data sources this run")
    src = [("NSE delivery bhavcopy days", st.get("bhavcopy_days")), ("F&O OI days", st.get("fo_days")),
           ("Bulk deals", st.get("bulk_today") or st.get("bulk_history_api")),
           ("Block deals", st.get("block_today") or st.get("block_history_api")),
           ("Insider/PIT", st.get("insider")), ("ASM/GSM lists", st.get("asm_gsm")),
           ("Price bands", st.get("price_bands")), ("Results calendar", st.get("events")),
           ("Pledge data", st.get("pledge"))]
    L.append(", ".join(f"{n}: {('ok' if v is True else v) if v not in (None, False, 0) else NA}" for n, v in src))
    L.append("")
    if not res["sectors"].empty:
        L.append("## Sector rotation (equal-weight industry baskets, 20-day)")
        L.append("| Rank | Industry | 20d return | vs Nifty | Uptrend | Stocks |")
        L.append("|---|---|---|---|---|---|")
        for ind, s in res["sectors"].head(12).iterrows():
            L.append(f"| {s['rank']:.0f} | {ind} | {_fmt(s['ret20'], 1, True)} | {_fmt(s['rs_vs_nifty'], 1, True)} | "
                     f"{'yes' if s['uptrend'] == 1 else 'no'} | {int(s['stocks'])} |")
        L.append("")
    titles = {"A": "Watchlist A - Institutional activity (confirmed disclosures)",
              "B": "Watchlist B - Potential smart money accumulation (inferred, below resistance)",
              "C": "Watchlist C - Breakouts today with reward:risk of at least 1:2"}
    for key in ("A", "B", "C"):
        wl = res[key]
        L.append(f"## {titles[key]} ({len(wl)})")
        if wl.empty:
            L.append("None today.")
            L.append("")
            continue
        L.append("| # | Symbol | Score | Verdict | Close | RVOL | Deliv% | Trigger | Stop | T1 | R:R |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for i, (_, r) in enumerate(wl.head(25).iterrows(), 1):
            plan = r["plan_allowed"]
            L.append(f"| {i} | {r['symbol']} | {r['score']:.1f} | {r['verdict']} | {_fmt(r['close'])} | "
                     f"{_fmt(r['rvol'])} | {_fmt(r['deliv_pct'], 1)} | {_fmt(r.get('trigger'))} | "
                     f"{_fmt(r.get('stop')) if plan else '-'} | {_fmt(r.get('t1')) if plan else '-'} | "
                     f"{_fmt(r.get('rr')) if plan else '-'} |")
        L.append("")
    L.append("## Stock details")
    shown = pd.concat([res["C"].head(10), res["B"].head(10), res["A"].head(10)]).drop_duplicates("symbol")
    for _, r in shown.iterrows():
        L.append(stock_card(r, res))
    traps = res["scored"][res["scored"]["verdict"].isin(["OPERATOR TRAP", "DISTRIBUTION"])].sort_values("rvol", ascending=False)
    if not traps.empty:
        L.append("## Avoid list (traps and distribution)")
        for _, r in traps.head(15).iterrows():
            L.append(f"- {r['symbol']}: {r['verdict']} - {'; '.join(r['red_flags'])}")
        L.append("")
    L.append(f"_Scan took {res['seconds']:.1f} s._")
    md = "\n".join(L)
    mdp = folder / "report.md"
    mdp.write_text(md, encoding="utf-8")
    paths["md"] = mdp
    hp = folder / "report.html"
    hp.write_text(md_to_html(md, f"Smart money scan {d:%d %b %Y}"), encoding="utf-8")
    paths["html"] = hp
    (Path(settings.reports_dir) / "latest.html").write_text(hp.read_text(encoding="utf-8"), encoding="utf-8")
    return paths


def md_to_html(md: str, title: str) -> str:
    """Tiny Markdown subset -> HTML (headings, tables, lists, bold). No external deps."""
    out, in_table, in_list = [], False, False
    for line in md.splitlines():
        esc = html.escape(line)
        esc = _bold(esc)
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if set("".join(cells)) <= set("-"):
                continue
            if not in_table:
                out.append("<table>")
                in_table = True
                out.append("<tr>" + "".join(f"<th>{_bold(html.escape(c))}</th>" for c in cells) + "</tr>")
            else:
                out.append("<tr>" + "".join(f"<td>{_bold(html.escape(c))}</td>" for c in cells) + "</tr>")
            continue
        if in_table:
            out.append("</table>")
            in_table = False
        if line.lstrip().startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{esc.lstrip()[2:]}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if line.startswith("### "):
            out.append(f"<h3>{esc[4:]}</h3>")
        elif line.startswith("## "):
            out.append(f"<h2>{esc[3:]}</h2>")
        elif line.startswith("# "):
            out.append(f"<h1>{esc[2:]}</h1>")
        elif line.strip().startswith("_") and line.strip().endswith("_") and len(line.strip()) > 2:
            out.append(f"<p><i>{esc.strip()[1:-1]}</i></p>")
        elif line.strip():
            out.append(f"<p>{esc}</p>")
    if in_table:
        out.append("</table>")
    if in_list:
        out.append("</ul>")
    css = ("body{font-family:system-ui,sans-serif;max-width:1100px;margin:auto;padding:16px;line-height:1.45}"
           "table{border-collapse:collapse;margin:8px 0;font-size:14px}td,th{border:1px solid #ccc;padding:4px 8px}"
           "th{background:#f2f2f2}h3{margin-top:28px;border-top:1px solid #ddd;padding-top:12px}")
    return f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title><style>{css}</style></head><body>{''.join(out)}</body></html>"


def _bold(s: str) -> str:
    parts = s.split("**")
    return "".join(f"<b>{p}</b>" if i % 2 else p for i, p in enumerate(parts))
