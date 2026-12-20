"""Build the static website for GitHub Pages (run by .github/workflows/site.yml).

    python -m gh_site.run [auto|evening|prices] [--backtest]

* evening : download end-of-day data (NSE, Yahoo fallback), score, update watchlists
* prices  : fetch the latest prices (Upstox if the UPSTOX_ACCESS_TOKEN secret is set,
            otherwise Yahoo), move stocks on the trade board, send Telegram alerts for moves
* auto    : evening when the scan is missing or a newer trading day is due, otherwise prices

Writes site/index.html and site/data/{snapshot,live,backtest}.json. The page reads those
files and refreshes itself; GitHub's schedule decides how often they change.
"""
from __future__ import annotations

import json
import logging
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from smart_money.nse import now_ist  # noqa: E402
from webapp.engine import Engine, _last_publishable_day, market_open_now  # noqa: E402

log = logging.getLogger("gh_site")


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    mode = argv[0] if argv and not argv[0].startswith("--") else "auto"
    want_bt = "--backtest" in argv
    now = now_ist()
    eng = Engine(ROOT)
    eng.note(f"Run started ({mode})")
    if eng.has_token():
        eng.check_token(force=True)
        eng.note(eng.token_state["msg"])

    have = ((eng.snapshot or {}).get("eod_date") or "")[:10]
    evening = mode == "evening" or (mode == "auto" and (not eng.snapshot or have < str(_last_publishable_day(now))))
    if evening:
        clean_marks(eng)
        eng.run_evening()
        if eng.snapshot and (want_bt or not eng.backtest_path.exists() or now.weekday() == 4):
            eng.backtest_running = True
            eng._run_backtest()

    if mode == "fundamentals" and eng.snapshot:
        from smart_money.scanner import run_scan
        eng.update_fundamentals(run_scan(eng.settings())["feat"], max_new=600)

    if eng.snapshot:
        yahoo = eng.price_mode() == "yahoo"
        eng._refresh_quotes(now, yahoo)          # blocking refresh for this run
        moved = eng.update_board()
        if moved and market_open_now(now):
            eng._send("Trade board update (paper tracking, not orders):\n" + "\n".join(moved[:10]))
        if market_open_now(now) or evening or mode == "intraday":
            intraday_charts(eng)
        # Since rules v2 the alerts are the trade board's moves (pullback buy entered, target, stop),
        # logged by update_board. The old breakout alerts are off: those rules lost money in the backtest.

    write_site(eng)
    return 0


def run_alerts(eng: Engine) -> None:
    """Breakout alerts with the same rules as the live monitor, fed by this run's quotes.
    The monitor's state (alerts already sent today) is saved in data/ between runs."""
    from smart_money.live import NIFTY_KEY, LiveMonitor
    s = eng.settings()
    qc = eng.quote_cache
    ticks = qc.get("ticks") or {}
    if not ticks or not (s.data_dir / "watchlist_latest.json").exists():
        return

    class _Keys:                      # Yahoo ticks are keyed by symbol
        token = None
        def keys_for(self, syms):
            return {x: x for x in syms}

    try:
        mon = LiveMonitor(s, _Keys())
        mon.lcfg = {**mon.lcfg, "radar": False}
        mon.load(use_own_curves=False)
        batch = [{**t, "key": mon.stocks[sym].key} for sym, t in ticks.items() if sym in mon.stocks]
        if qc.get("nifty"):
            batch.append({**qc["nifty"], "key": NIFTY_KEY})
        before = sum(len(x.alerted) for x in mon.stocks.values())
        mon.process(batch, source=qc.get("tick_source", "quote"))
        after = sum(len(x.alerted) for x in mon.stocks.values())
        eng.note(f"Checked {len(batch)} prices for breakout alerts ({after - before} new)")
    except Exception as exc:  # noqa: BLE001
        log.exception("alerts failed")
        eng.note(f"Breakout alert check failed: {exc}")


def intraday_charts(eng: Engine) -> None:
    """15-minute candles (1-hour is joined from them in the page) for every stock that has a chart."""
    from smart_money.charts import build_intraday, build_intraday_nse, build_intraday_yahoo, chart_symbols
    snap = eng.snapshot or {}
    d = eng.settings().data_dir
    syms = chart_symbols(d / "charts")
    syms += [x["symbol"] for x in snap.get("stocks", []) if x.get("lists") and x["symbol"] not in syms]
    syms += [k for k in eng.board.get("items", {}) if k not in syms]
    out = d / "charts_intraday"
    try:
        n, src = 0, ""
        if eng.price_mode() == "upstox":
            try:
                n, src = build_intraday(eng.client(), syms, out, cache_dir=d / "intraday_upstox"), "Upstox"
            except Exception as exc:  # noqa: BLE001
                eng.note(f"Upstox 15-minute candles failed, trying the backups: {exc}")
        if n < len(syms) // 2:  # backup 1: Yahoo Finance, for what Upstox did not give
            done = {f.stem for f in out.glob("*.json")} if n else set()
            rest = [s for s in syms if "".join(ch for ch in s if ch.isalnum() or ch in "-_&") not in done]
            m = build_intraday_yahoo(rest, out)
            if m:
                n, src = n + m, (src + " and Yahoo") if src else "Yahoo"
        if not n:      # backup 2: NSE's minute prices for the latest session (no volume)
            n, src = build_intraday_nse(syms, d / "intraday_nse", out), "NSE"
        keep = {"".join(ch for ch in s if ch.isalnum() or ch in "-_&") for s in syms}
        for f in out.glob("*.json"):
            if f.stem not in keep:
                f.unlink()
        eng.note(f"15-minute chart candles updated for {n} of {len(syms)} stocks from {src}")
    except Exception as exc:  # noqa: BLE001
        log.exception("intraday charts failed")
        eng.note(f"15-minute charts skipped: {exc}")


def clean_marks(eng: Engine) -> None:
    """Once: forget 'file missing' markers saved by an early run that NSE refused, so those days are tried again."""
    from smart_money.nse import MISSING_MARK
    base = eng.settings().data_dir / "nse"
    flag = base / ".marks_cleaned_v1"
    if flag.exists() or not base.exists():
        return
    n = 0
    for sub in ("bhav", "indices"):
        for p in (base / sub).glob("*.csv"):
            if p.stat().st_size == len(MISSING_MARK) and p.read_bytes() == MISSING_MARK:
                p.unlink()
                n += 1
    flag.write_text(str(n))
    eng.note(f"Cleared {n} old 'missing day' markers")


def write_site(eng: Engine) -> None:
    site = ROOT / "site"
    data = site / "data"
    data.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "webapp" / "static" / "index.html", site / "index.html")
    shutil.copytree(ROOT / "webapp" / "static" / "vendor", site / "vendor", dirs_exist_ok=True)
    s_data = eng.settings().data_dir
    for sub in ("charts", "charts_intraday"):
        dst = data / sub
        if dst.exists():
            shutil.rmtree(dst)
        if (s_data / sub).exists():
            shutil.copytree(s_data / sub, dst)
    (site / ".nojekyll").write_text("")
    snap = eng.snapshot
    live = eng.live() if snap else {"now_ist": now_ist().isoformat(timespec="seconds"), "market_open": False,
                                    "rows": {}, "board": {"items": [], "closed": [], "summary": {}}, "source": ""}
    status = eng.status()
    status["token"] = (eng.token_state["msg"] if eng.has_token()
                       else "No Upstox token yet - using free Yahoo prices. Add UPSTOX_ACCESS_TOKEN as a repository secret later.")
    files = {"snapshot": {"snapshot": snap, "version": status["snapshot_version"]},
             "live": {"live": live, "status": status},
             "backtest": {"backtest": eng.backtest(), "running": False}}
    if (s_data / "fund.json").exists():
        shutil.copy(s_data / "fund.json", data / "fund.json")
    for name, obj in files.items():
        (data / f"{name}.json").write_text(json.dumps(obj, default=str), encoding="utf-8")
    log.info("Site written: %s", ", ".join(f"{k}.json" for k in files))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
