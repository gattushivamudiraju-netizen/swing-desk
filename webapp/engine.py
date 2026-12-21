"""Background engine for the phone website.

Runs the same scanner as the command line version, on a schedule:
  * evening scan after NSE publishes data (~7:15 PM IST), and at first start
  * live monitor on the Upstox feed during market hours (9:10 AM - 3:30 PM IST)
and keeps a JSON snapshot the web page reads. Live prices always come from
Upstox with their tick time; scores are end-of-day and labelled that way.

Secrets come only from environment variables (the hosting service's secret
settings). They are never written to the page, the snapshot or the logs.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from smart_money import scoring
from smart_money.config import load_settings
from smart_money.nse import now_ist

log = logging.getLogger("webapp")

NIFTY_KEY = "NSE_INDEX|Nifty 50"
OPEN_M, CLOSE_M = 9 * 60 + 15, 15 * 60 + 30
DISCLAIMER = ("Research tool, not investment advice. Exchange data shows what traded, never who bought or why. "
              "A high score means the footprints look like accumulation; it can still fail. Check the chart and "
              "the news, use the stop-loss, and risk only what you can afford to lose. This site only shows "
              "alerts; it never places orders.")


def clean(v):
    """Make a value JSON safe (numpy, NaN, timestamps)."""
    if v is None:
        return None
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else round(f, 2)
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return v.isoformat()
    if isinstance(v, (list, tuple, set)):
        return [clean(x) for x in v]
    if isinstance(v, dict):
        return {str(k): clean(x) for k, x in v.items()}
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return v


def write_config_from_env(root: Path) -> None:
    """config.toml from the settings: environment variables (hosting service) or the local .env (phone)."""
    from smart_money.config import load_env_file
    env = {**load_env_file(root / ".env"), **{k: v for k, v in os.environ.items() if v}}
    capital = env.get("CAPITAL", "500000")
    risk = env.get("RISK_PER_TRADE_PCT", "1.0")
    scheme = env.get("WEIGHTS_SCHEME", "prompt1")
    channels = ["console"]
    if env.get("TELEGRAM_BOT_TOKEN") and env.get("TELEGRAM_CHAT_ID"):
        channels.append("telegram")
    pause = env.get("PAUSE_ALERTS_IN_RISK_OFF", "false").lower() in ("1", "true", "yes")
    try:
        capital = float(capital)
        risk = float(risk)
    except ValueError:
        capital, risk = 500000.0, 1.0
    if scheme not in ("prompt1", "prompt2"):
        scheme = "prompt1"
    txt = (f"[general]\ncapital = {capital}\nrisk_per_trade_pct = {risk}\n\n"
           f"[weights]\nscheme = \"{scheme}\"\n\n"
           f"[regime]\npause_alerts_in_risk_off = {'true' if pause else 'false'}\n\n"
           f"[alerts]\nchannels = {json.dumps(channels)}\n")
    (root / "config.toml").write_text(txt, encoding="utf-8")


def market_open_now(now: datetime) -> bool:
    m = now.hour * 60 + now.minute
    return now.weekday() < 5 and OPEN_M <= m < CLOSE_M


class Engine:
    def __init__(self, root: Path):
        self.root = Path(root)
        if os.environ.get("UPSTOX_ANALYTICS_TOKEN") and not os.environ.get("UPSTOX_ACCESS_TOKEN"):
            os.environ["UPSTOX_ACCESS_TOKEN"] = os.environ["UPSTOX_ANALYTICS_TOKEN"]
        write_config_from_env(self.root)
        self.lock = threading.RLock()
        self.notes: deque = deque(maxlen=40)
        self.phase = "Starting"
        self.busy = False
        self.snapshot: dict | None = None
        self.snapshot_version = 0
        self.monitor = None
        self.monitor_thread: threading.Thread | None = None
        self.monitor_starts: dict[str, int] = {}
        self.monitor_last_start = 0.0
        self.token_state = {"ok": None, "checked": 0.0, "msg": "not checked yet"}
        self.quote_cache = {"at": 0.0, "rows": {}, "nifty": {}, "error": None}
        self.quote_lock = threading.Lock()
        self.last_scan_try = 0.0
        self.scan_requested = False
        self.done: dict[str, str] = {}
        self.board_lock = threading.Lock()
        self.last_board = 0.0
        self.backtest_running = False
        self._load_snapshot()
        from webapp import board as B
        self.board = B.load(self.board_path)
        if self.snapshot:
            B.sync(self.board, self.snapshot, now_ist().date())

    # ------------------------------------------------------------ helpers
    def settings(self):
        return load_settings(self.root)

    def client(self):
        from smart_money.upstox import UpstoxClient
        s = self.settings()
        return UpstoxClient(s.secret("UPSTOX_ACCESS_TOKEN"), s.data_dir / "upstox")

    def note(self, msg: str) -> None:
        line = f"{now_ist():%d-%b %H:%M:%S} {msg}"
        log.info(msg)
        with self.lock:
            self.notes.append(line)

    def price_mode(self) -> str:
        return "upstox" if self.has_token() and self.token_state.get("ok") is not False else "yahoo"

    def has_token(self) -> bool:
        return bool(self.settings().secret("UPSTOX_ACCESS_TOKEN"))

    def check_token(self, force: bool = False) -> bool:
        if not self.has_token():
            self.token_state = {"ok": None, "checked": time.time(),
                                "msg": "No Upstox token yet - using free Yahoo prices (may be delayed a few minutes). To add Upstox later, on the phone run: bash ~/smart-money-scanner/termux/setup.sh token"}
            return False
        if not force and time.time() - self.token_state["checked"] < 600 and self.token_state["ok"] is not None:
            return bool(self.token_state["ok"])
        ok = self.client().check_token()
        self.token_state = {"ok": ok, "checked": time.time(),
                            "msg": "Upstox token works" if ok else
                            "Upstox did not accept the token. Make a new Analytics Token in Upstox and save it again "
                            "(phone: run  bash ~/smart-money-scanner/termux/setup.sh token )."}
        return ok

    # ------------------------------------------------------------ snapshot
    @property
    def snap_path(self) -> Path:
        return self.settings().data_dir / "web_snapshot.json"

    def _load_snapshot(self) -> None:
        p = self.snap_path
        if p.exists():
            try:
                self.snapshot = json.loads(p.read_text(encoding="utf-8"))
                self.snapshot_version = int(time.time())
            except (OSError, ValueError):
                self.snapshot = None

    @property
    def board_path(self) -> Path:
        return self.settings().data_dir / "board.json"

    @property
    def backtest_path(self) -> Path:
        return self.settings().data_dir / "backtest_web.json"

    def _save_snapshot(self, snap: dict) -> None:
        tmp = self.snap_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(snap, default=str), encoding="utf-8")
        tmp.replace(self.snap_path)
        with self.lock:
            self.snapshot = snap
            self.snapshot_version = int(time.time())
        from webapp import board as B
        with self.board_lock:
            B.sync(self.board, snap, now_ist().date())
            B.save(self.board_path, self.board)

    # ------------------------------------------------------------ main loop
    def start(self) -> None:
        threading.Thread(target=self._loop, name="engine", daemon=True).start()

    def _loop(self) -> None:
        self.note("Site started")
        try:
            self.check_token(force=True)
            self.note(self.token_state["msg"])
        except Exception as exc:  # noqa: BLE001
            self.note(f"Token check failed: {exc}")
        while True:
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                log.exception("engine tick failed")
                self.note(f"Error: {exc}")
            time.sleep(20)

    def _tick(self) -> None:
        now = now_ist()
        today = str(now.date())
        m = now.hour * 60 + now.minute
        weekday = now.weekday() < 5
        in_live_window = weekday and 9 * 60 + 10 <= m < CLOSE_M

        # morning token check (Telegram message if it fails)
        if weekday and 8 * 60 + 50 <= m < 9 * 60 + 10 and self.done.get("token") != today:
            self.done["token"] = today
            if self.has_token() and not self.check_token(force=True):
                self._send("Upstox token problem: " + self.token_state["msg"] + " Using Yahoo prices until it is fixed.")

        if self._scan_due(now, in_live_window):
            self.run_evening()

        if in_live_window and not self._monitor_running() and self.snapshot:
            starts = self.monitor_starts.get(today, 0)
            if starts < 6 and time.time() - self.monitor_last_start > 120:
                self.monitor_starts[today] = starts + 1
                self.monitor_last_start = time.time()
                self._start_monitor()
        if market_open_now(now) and time.time() - self.last_board > 30:
            self.last_board = time.time()
            threading.Thread(target=self.update_board, daemon=True).start()
        if not in_live_window:
            self.phase = "Market closed" if not self.busy else self.phase
        if self.snapshot and not self.busy and not self.backtest_running and not self.backtest_path.exists() \
                and not market_open_now(now) and self.done.get("auto_backtest") != str(now.date()):
            self.done["auto_backtest"] = str(now.date())
            self.request_backtest()

    def _scan_due(self, now: datetime, in_live_window: bool) -> bool:
        if self.busy:
            return False
        if self.scan_requested:
            self.scan_requested = False
            return True
        if time.time() - self.last_scan_try < 45 * 60:
            return False
        if self.snapshot is None:
            return True                      # first start: build a watchlist straight away
        want = _last_publishable_day(now)
        have = (self.snapshot.get("eod_date") or "")[:10]
        # During market hours this only happens when the site was off last evening
        # (a phone switched off overnight): catch up so the live watchlist isn't a day old.
        return have < str(want)

    # ------------------------------------------------------------ evening job
    def run_evening(self) -> None:
        from smart_money.data import fetch
        from smart_money.scanner import run_scan
        from smart_money.tracker import update_outcomes
        self.busy = True
        self.last_scan_try = time.time()
        try:
            s = self.settings()
            self.phase = "Downloading end-of-day data from NSE (first run takes 10-15 minutes)"
            self.note(self.phase)
            days = int(os.environ.get("HISTORY_DAYS", "300"))
            st = fetch(s, days=days, progress=self.note)
            mode = "NSE archives"
            if not st.get("bhavcopy_days") or st.get("bhavcopy_days", 0) < 60:
                have = len(list((s.data_dir / "nse" / "bhav").glob("sec_bhavdata_full_*.csv")))
                if have < 60 or not st.get("nse_reachable", True):
                    if self.has_token():
                        self.phase = "NSE is blocking downloads - building price history from Upstox candles"
                        self.note(self.phase)
                        self.upstox_fallback(s, days)
                        mode = "Upstox daily candles (no delivery data)"
                    else:
                        self.phase = "NSE is blocking downloads - building price history from Yahoo"
                        self.note(self.phase)
                        self.yahoo_fallback(s)
                        mode = "Yahoo daily candles (no delivery data)"
            st["price_source"] = mode
            (s.data_dir / "fetch_status.json").write_text(json.dumps(st, indent=2))
            self.phase = "Scoring stocks"
            self.note(self.phase)
            res = run_scan(s)
            try:
                update_outcomes(s)
            except Exception as exc:  # noqa: BLE001
                self.note(f"Alert outcome update skipped: {exc}")
            snap = build_snapshot(s, res, st)
            prev = (self.snapshot or {}).get("eod_date")
            self._save_snapshot(snap)
            try:
                from smart_money.charts import build_all
                with self.board_lock:
                    extra = list(self.board.get("items", {}))
                n = build_all(res["feat"], snap, s.data_dir / "charts", extra)
                self.note(f"Charts written for {n} stocks")
            except Exception as exc:  # noqa: BLE001
                log.exception("charts failed")
                self.note(f"Charts skipped: {exc}")
            try:
                self.update_fundamentals(res["feat"])
            except Exception as exc:  # noqa: BLE001
                log.exception("fundamentals failed")
                self.note(f"Fundamentals skipped: {exc}")
            self.note(f"Scan done for {res['as_of']:%d-%b-%Y}: {len(res.get('P', []))} pullback buys, {len(res['C'])} breakouts, "
                      f"{len(res['B'])} near breakout, {len(res['A'])} with institutional disclosures")
            if prev != snap["eod_date"]:
                self._send_summary(snap)
        except Exception as exc:  # noqa: BLE001
            log.exception("evening job failed")
            self.note(f"Scan failed: {exc}")
        finally:
            self.busy = False
            self.phase = "Idle"

    def update_fundamentals(self, feat, max_new: int = 120) -> int:
        """P/E, results and demand for every scanned stock, written to data/fund.json."""
        import tempfile
        from smart_money import fundamentals as fm
        from smart_money.charts import chart_symbols
        from smart_money.nse import NSEClient
        s = self.settings()
        last_rows = feat.sort_values("date").groupby("symbol").tail(1)
        cols = ["close", "deliv_pct", "deliv_avg_pct", "deliv_qty5", "deliv_qty20", "rvol", "updown_vol_ratio", "ema20"]
        last = {}
        for r in last_rows.itertuples():
            last[r.symbol] = {c: (None if pd.isna(getattr(r, c, None)) else float(getattr(r, c)))
                              for c in cols if hasattr(r, c)}
        first = [x for x in chart_symbols(s.data_dir / "charts") if x in last]
        syms = first + sorted(x for x in last if x not in set(first))
        client = NSEClient(Path(tempfile.gettempdir()) / "nse_fund", delay=0.8, timeout=20)
        raw = fm.fetch(syms, s.data_dir / "fundamentals", client, max_new=max_new, progress=self.note)
        items = fm.build(raw, last)
        out = {}
        for sym in syms:
            out[sym] = {**(items.get(sym) or {"fund_label": "Not fetched yet", "fund_checks": []}), **fm.demand(last[sym])}
        eod = (self.snapshot or {}).get("eod_date")
        (s.data_dir / "fund.json").write_text(json.dumps({"eod_date": eod, "items": out}, default=str), encoding="utf-8")
        n_strong = sum(1 for v in out.values() if v.get("fund_label") == "Strong")
        self.note(f"Fundamentals ready for {len(items)} of {len(out)} stocks ({n_strong} fundamentally strong)")
        return len(items)

    def upstox_fallback(self, s, days: int) -> None:
        """Price history from Upstox daily candles when NSE blocks this server. No delivery data."""
        from smart_money.data import load_universe
        from smart_money.upstox import build_panel_from_upstox
        c = self.client()
        if not c.token:
            raise RuntimeError("NSE is blocked and no Upstox token is set, so there is no data source.")
        uni = load_universe(s)
        if uni is not None:
            syms = uni["symbol"].tolist()
        else:
            syms = liquid_universe_from_upstox(c, 500)
            self.note(f"Nifty 500 list unavailable - using the {len(syms)} most traded NSE stocks from Upstox quotes")
        panel = build_panel_from_upstox(c, syms, days=days + 20)
        if panel.empty:
            raise RuntimeError("Upstox returned no candles - check the token")
        folder = s.data_dir / "nse" / "bhav"
        folder.mkdir(parents=True, exist_ok=True)
        for d, part in panel.groupby("date"):
            p = folder / f"sec_bhavdata_full_{d:%d%m%Y}.csv"
            if p.exists() and p.stat().st_size > 100:
                continue
            out = pd.DataFrame({
                "SYMBOL": part["symbol"], "SERIES": "EQ", "DATE1": d.strftime("%d-%b-%Y"),
                "PREV_CLOSE": part["prev_close"], "OPEN_PRICE": part["open"], "HIGH_PRICE": part["high"],
                "LOW_PRICE": part["low"], "LAST_PRICE": part["close"], "CLOSE_PRICE": part["close"],
                "AVG_PRICE": "", "TTL_TRD_QNTY": part["volume"], "TURNOVER_LACS": part["turnover_lacs"],
                "NO_OF_TRADES": "", "DELIV_QTY": "-", "DELIV_PER": "-"})
            out.to_csv(p, index=False)
        # Nifty 50 closes for relative strength and the market regime
        idx = s.data_dir / "nse" / "indices"
        idx.mkdir(parents=True, exist_ok=True)
        end = date.today()
        try:
            n = c.daily_candles(NIFTY_KEY, end - timedelta(days=int(days * 1.5) + 30), end)
        except Exception as exc:  # noqa: BLE001
            self.note(f"Nifty 50 candles unavailable: {exc}")
            n = pd.DataFrame()
        for r in n.itertuples():
            d = pd.Timestamp(r.ts).tz_localize(None) if pd.Timestamp(r.ts).tzinfo else pd.Timestamp(r.ts)
            p = idx / f"ind_close_all_{d:%d%m%Y}.csv"
            if p.exists() and p.stat().st_size > 100:
                continue
            p.write_text("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\n"
                         f"Nifty 50,{d:%d-%m-%Y},{r.open},{r.high},{r.low},{r.close}\n")

    def yahoo_fallback(self, s) -> None:
        """Price history from Yahoo when NSE blocks downloads and no Upstox token is set."""
        from smart_money.data import load_universe
        from smart_money.yahoo import NIFTY, YahooClient, build_panel_from_yahoo
        uni = load_universe(s)
        y = YahooClient()
        if uni is not None:
            panel = build_panel_from_yahoo(y, uni["symbol"].tolist(), progress=self.note)
        else:
            # No Nifty 500 list (NSE blocked): take every NSE equity from Upstox's public instrument
            # list (no login needed), get Yahoo history, keep the 500 most traded.
            from smart_money.upstox import UpstoxClient
            syms = UpstoxClient(None, s.data_dir / "upstox").instruments()["symbol"].tolist()
            self.note(f"Nifty 500 list unavailable - checking {len(syms)} NSE stocks on Yahoo to find the 500 most traded")
            panel = build_panel_from_yahoo(y, syms, progress=self.note)
            if not panel.empty:
                recent = panel[panel["date"] >= panel["date"].max() - pd.Timedelta(days=30)]
                top = recent.groupby("symbol")["turnover_lacs"].mean().sort_values(ascending=False)
                top = top[recent.groupby("symbol")["close"].last().reindex(top.index) >= 50].head(500).index
                panel = panel[panel["symbol"].isin(top)]
        if panel.empty:
            raise RuntimeError("Yahoo returned no price history")
        self._write_panel(s, panel)
        n = y.daily(NIFTY)
        self._write_nifty(s, [(r.date, r.open, r.high, r.low, r.close) for r in n.itertuples()])

    def _write_panel(self, s, panel: pd.DataFrame) -> None:
        folder = s.data_dir / "nse" / "bhav"
        folder.mkdir(parents=True, exist_ok=True)
        for d, part in panel.groupby("date"):
            p = folder / f"sec_bhavdata_full_{d:%d%m%Y}.csv"
            if p.exists() and p.stat().st_size > 100:
                continue
            pd.DataFrame({
                "SYMBOL": part["symbol"], "SERIES": "EQ", "DATE1": d.strftime("%d-%b-%Y"),
                "PREV_CLOSE": part["prev_close"], "OPEN_PRICE": part["open"], "HIGH_PRICE": part["high"],
                "LOW_PRICE": part["low"], "LAST_PRICE": part["close"], "CLOSE_PRICE": part["close"],
                "AVG_PRICE": "", "TTL_TRD_QNTY": part["volume"], "TURNOVER_LACS": part["turnover_lacs"],
                "NO_OF_TRADES": "", "DELIV_QTY": "-", "DELIV_PER": "-"}).to_csv(p, index=False)

    def _write_nifty(self, s, rows) -> None:
        idx = s.data_dir / "nse" / "indices"
        idx.mkdir(parents=True, exist_ok=True)
        for d, o, h, l, c in rows:
            d = pd.Timestamp(d)
            d = d.tz_localize(None) if d.tzinfo else d
            p = idx / f"ind_close_all_{d:%d%m%Y}.csv"
            if p.exists() and p.stat().st_size > 100:
                continue
            p.write_text("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\n"
                         f"Nifty 50,{d:%d-%m-%Y},{o},{h},{l},{c}\n")

    # ------------------------------------------------------------ trade board
    def update_board(self) -> list[str]:
        from webapp import board as B
        now = now_ist()
        try:
            lv = self.live()
            rows = dict(lv["rows"])
            open_syms = [s for s, it in self.board.get("items", {}).items() if s not in rows]
            if open_syms:
                rows.update(self._quotes_for(open_syms[:40], now))
            with self.board_lock:
                moved = B.update(self.board, rows, now, int(self.settings()["backtest"]["max_hold_days"]),
                                 float(self.settings()["live"]["max_chase_atr"]))
                B.save(self.board_path, self.board)
            for m in moved:
                self.note("Trade board: " + m)
            if moved:
                self._log_board_alerts(moved, rows, now)
            return moved
        except Exception as exc:  # noqa: BLE001
            log.warning("board update failed: %s", exc)
            return []

    def _log_board_alerts(self, moved: list[str], rows: dict, now: datetime) -> None:
        """Board moves (pullback buy entered, target, stop) go into the Alerts tab."""
        from smart_money.alerts import Alerter
        kinds = [("not entering", "TOO HIGH, NOT ENTERED"), ("entered", "PULLBACK BUY ENTERED"),
                 ("stop-loss", "STOP-LOSS HIT"), ("target", "TARGET HIT"), ("expired", "EXPIRED")]
        try:
            al = Alerter(self.settings())
            for m in moved:
                sym = m.split(" ", 1)[0]
                kind = next((k for w, k in kinds if w in m.lower()), "BOARD")
                al._append({"alert_id": f"{now:%Y%m%d}-{sym}-{kind}", "time_ist": now.isoformat(timespec="seconds"),
                            "date": str(now.date()), "symbol": sym, "type": kind,
                            "ltp": (rows.get(sym) or {}).get("ltp"), "message": m, "data_source": rows.get(sym, {}).get("source")})
        except Exception as exc:  # noqa: BLE001
            log.warning("could not log board alerts: %s", exc)

    def _quotes_for(self, syms: list[str], now: datetime) -> dict:
        """Prices for board stocks that the watchlist feed doesn't cover (earlier days' entries)."""
        out = {}
        if self.price_mode() == "yahoo":
            from smart_money.yahoo import SOURCE, YahooClient
            y = YahooClient()
            for s in syms:
                t = y.tick(s)
                if t:
                    out[s] = _row(t, _ist_from_ms(t["ltt"]) if t.get("ltt") else now, None, SOURCE, [])
            return out
        from smart_money.upstox import parse_quote
        c = self.client()
        keys = c.keys_for(syms)
        rev = {v: k for k, v in keys.items()}
        for key, v in c.full_quotes(list(keys.values())).items():
            if key in rev:
                t = parse_quote(key, v)
                out[rev[key]] = _row(t, _ist_from_ms(t["ltt"]) if t.get("ltt") else now, None, "Upstox REST quote", [])
        return out

    # ------------------------------------------------------------ backtest
    def request_backtest(self) -> bool:
        if self.backtest_running or self.busy:
            return False
        self.backtest_running = True
        threading.Thread(target=self._run_backtest, daemon=True).start()
        return True

    def _run_backtest(self) -> None:
        from smart_money.backtest import run_backtest_v2
        try:
            self.note("Backtest started on the cached history")
            res = run_backtest_v2(self.settings())
            out = backtest_json(res)
            tmp = self.backtest_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, default=str), encoding="utf-8")
            tmp.replace(self.backtest_path)
            self.note(f"Backtest done: {out['overall'].get('trades', 0)} trades from {out['start']} to {out['end']}")
        except Exception as exc:  # noqa: BLE001
            log.exception("backtest failed")
            self.note(f"Backtest failed: {exc}")
        finally:
            self.backtest_running = False

    def backtest(self) -> dict | None:
        try:
            return json.loads(self.backtest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def request_scan(self) -> bool:
        if self.busy:
            return False
        self.scan_requested = True
        self.last_scan_try = 0
        return True

    # ------------------------------------------------------------ live monitor
    def _monitor_running(self) -> bool:
        return self.monitor_thread is not None and self.monitor_thread.is_alive()

    def _start_monitor(self) -> None:
        from smart_money.live import LiveMonitor
        if not self.has_token() or not self.check_token(force=True):
            if self.has_token():
                self.note("Upstox token not accepted - watching with Yahoo prices instead")
            return self._start_yahoo_monitor()
        s = self.settings()
        mon = LiveMonitor(s, self.client())

        def run():
            try:
                self.phase = "Loading live monitor"
                mon.load(use_own_curves=True)
                self.monitor = mon
                self.note(f"Live monitor watching {len(mon.stocks)} stocks on the Upstox feed")
                self.phase = "Live"
                mon.run_stream()
                self.note("Market closed - live monitor stopped")
            except Exception as exc:  # noqa: BLE001
                log.exception("live monitor failed")
                self.note(f"Live monitor stopped: {exc}")
            finally:
                self.phase = "Market closed"

        self.monitor_thread = threading.Thread(target=run, name="live", daemon=True)
        self.monitor_thread.start()

    def _start_yahoo_monitor(self) -> None:
        """Same breakout rules, fed by Yahoo quotes about once a minute (no VWAP, may be delayed)."""
        from smart_money.live import CLOSE, NIFTY_KEY as NK, LiveMonitor
        from smart_money.yahoo import NIFTY, SOURCE, YahooClient

        class _Keys:              # Yahoo needs no instrument keys: the symbol is the key
            token = None
            def keys_for(self, syms):
                return {x: x for x in syms}

        s = self.settings()
        mon = LiveMonitor(s, _Keys())
        mon.lcfg = {**mon.lcfg, "radar": False, "max_symbols": int(os.environ.get("YAHOO_MAX_SYMBOLS", "40"))}
        y = YahooClient()

        def run():
            try:
                self.phase = "Loading live monitor"
                mon.load(use_own_curves=False)
                self.monitor = mon
                self.note(f"Live monitor watching {len(mon.stocks)} stocks with Yahoo prices (about once a minute)")
                self.phase = "Live (Yahoo prices)"
                while True:
                    now = now_ist()
                    if (now.hour, now.minute) >= CLOSE:
                        break
                    t0 = time.time()
                    ticks = []
                    n = y.tick(NIFTY, NK)
                    if n:
                        ticks.append(n)
                    for st in list(mon.stocks.values()):
                        tk = y.tick(st.symbol, st.key)
                        if tk:
                            ticks.append(tk)
                    if ticks:
                        mon.last_msg_at = time.time()
                        mon.process(ticks, source=SOURCE)
                    mon.write_status()
                    time.sleep(max(5.0, 60 - (time.time() - t0)))
                self.note("Market closed - live monitor stopped")
            except Exception as exc:  # noqa: BLE001
                log.exception("yahoo monitor failed")
                self.note(f"Live monitor stopped: {exc}")
            finally:
                self.phase = "Market closed"

        self.monitor_thread = threading.Thread(target=run, name="live-yahoo", daemon=True)
        self.monitor_thread.start()

    # ------------------------------------------------------------ live data for the page
    def live(self) -> dict:
        now = now_ist()
        mon = self.monitor if self._monitor_running() else None
        rows: dict = {}
        nifty: dict = {}
        source_note = ""
        if mon is not None and mon.stocks:
            with mon.lock:
                for st in mon.stocks.values():
                    L = st.last
                    if not L.get("ltp"):
                        continue
                    t = mon.tick_time(st)
                    prv = mon.projected_rvol(st, t)
                    rows[st.symbol] = _row(L, t, prv, L.get("source", "LIVE Upstox feed"), sorted(st.alerted))
                nifty = dict(mon.nifty)
                regime_now = mon.live_regime()
            if type(getattr(mon, "c", None)).__name__ == "UpstoxClient":
                source_note = "Upstox live feed (websocket)"
                if time.time() - mon.last_msg_at > 90 and market_open_now(now):
                    source_note = "Upstox feed quiet - using REST quotes every 30 s"
            else:
                source_note = "Yahoo quotes about once a minute (may be delayed, no VWAP)"
        else:
            regime_now = (self.snapshot or {}).get("regime")
            q = self._rest_quotes(now)
            rows, nifty = q["rows"], q["nifty"]
            source_note = q.get("source", "") + (f" (error: {q['error']})" if q.get("error") else "")
        nf = None
        if nifty.get("ltp"):
            ltt = nifty.get("ltt")
            nt = _ist_from_ms(ltt) if ltt else None
            nf = {"ltp": clean(nifty.get("ltp")), "chg_pct": clean(nifty.get("chg_pct") if nifty.get("chg_pct") is not None else _chg(nifty)),
                  "time": nt.isoformat(timespec="seconds") if nt else nifty.get("time"),
                  "source": nifty.get("source") or ("Upstox" if self.price_mode() == "upstox" else "Yahoo")}
        elif self.snapshot and (self.snapshot.get("regime_detail") or {}).get("nifty"):
            rd = self.snapshot["regime_detail"]
            nf = {"ltp": clean(rd.get("nifty")), "chg_pct": clean(rd.get("nifty_chg_pct")), "time": None,
                  "source": "end-of-day close " + str(self.snapshot.get("eod_date"))}
        from webapp import board as B
        with self.board_lock:
            board = {"items": list(self.board.get("items", {}).values()), "closed": self.board.get("closed", [])[:60],
                     "updated": self.board.get("updated"), "summary": B.summary(self.board)}
        return {"now_ist": now.isoformat(timespec="seconds"), "market_open": market_open_now(now), "board": clean(board),
                "monitor_running": mon is not None, "source": source_note, "regime_now": regime_now,
                "nifty": nf, "rows": rows}

    def _rest_quotes(self, now: datetime) -> dict:
        """Latest quotes for the page, refreshed in the background so the page never waits."""
        yahoo = self.price_mode() == "yahoo"
        ttl = (60 if yahoo else 15) if market_open_now(now) else 600
        qc = self.quote_cache
        if (time.time() - qc["at"] >= ttl and self.snapshot and not getattr(self, "_refreshing", False)):
            self._refreshing = True
            threading.Thread(target=self._refresh_quotes, args=(now, yahoo), daemon=True).start()
        return self.quote_cache

    def _refresh_quotes(self, now: datetime, yahoo: bool) -> None:
        try:
            if yahoo:
                self._yahoo_quotes(now)
            else:
                self._upstox_quotes(now)
        finally:
            self._refreshing = False

    def _yahoo_quotes(self, now: datetime) -> None:
        from smart_money.live import default_volume_curve, minutes_since_open
        from smart_money.yahoo import NIFTY, SOURCE, YahooClient
        stocks = self.snapshot.get("stocks", [])
        listed = [x for x in stocks if x.get("lists")] + [x for x in stocks if not x.get("lists")]
        pick = listed[:int(os.environ.get("YAHOO_MAX_SYMBOLS", "40"))]
        y, curve, rows, ticks = YahooClient(), default_volume_curve(), {}, {}
        nifty = y.tick(NIFTY) or nse_nifty() or {}
        for x in pick:
            t = y.tick(x["symbol"])
            if not t:
                continue
            ticks[x["symbol"]] = t
            tt = _ist_from_ms(t["ltt"]) if t.get("ltt") else now
            prv = None
            if t.get("vtt") and x.get("avg_volume") and tt.date() == now.date():
                mm = int(np.clip(minutes_since_open(tt), 1, 375))
                prv = t["vtt"] / (x["avg_volume"] * max(float(curve[mm]), 0.02))
            rows[x["symbol"]] = _row(t, tt, prv, SOURCE, [])
        src = ("Yahoo quotes (may be delayed a few minutes)" if rows else
               "last end-of-day close: Yahoo refused this server, live prices start once the Upstox token is added")
        self.quote_cache = {"at": time.time(), "rows": rows or self.quote_cache["rows"], "nifty": nifty or self.quote_cache["nifty"],
                            "error": None, "source": src, "ticks": ticks,
                            "tick_source": "Yahoo (may be delayed)"}

    def quote_universe(self) -> list[str]:
        """Every stock the site shows: the scan's lists first, then the trade board, then every scanned stock."""
        out, seen = [], set()

        def add(sym):
            if sym and sym not in seen:
                seen.add(sym)
                out.append(sym)
        stocks = (self.snapshot or {}).get("stocks", [])
        for x in stocks:
            if x.get("lists"):
                add(x["symbol"])
        for k in self.board.get("items", {}):
            add(k)
        for x in stocks:
            add(x["symbol"])
        for pats in ((self.snapshot or {}).get("pattern_today") or {}).values():
            for x in pats:
                add(x.get("symbol"))
        f = self.settings().data_dir / "fund.json"
        if f.exists():
            try:
                for k in json.loads(f.read_text(encoding="utf-8")).get("items", {}):
                    add(k)
            except ValueError:
                pass
        return out

    def _upstox_quotes(self, now: datetime) -> None:
        with self.quote_lock:
            qc = self.quote_cache
            from smart_money.live import default_volume_curve, minutes_since_open
            from smart_money.upstox import parse_quote
            syms = self.quote_universe()
            avg = {x["symbol"]: x.get("avg_volume") for x in self.snapshot.get("stocks", [])}
            curve = default_volume_curve()
            try:
                c = self.client()
                keys = c.keys_for(syms)
                rev = {v: k for k, v in keys.items()}
                q = c.full_quotes(list(keys.values()) + [NIFTY_KEY])
                rows, nifty, ticks = {}, {}, {}
                for key, v in q.items():
                    t = parse_quote(key, v)
                    if key == NIFTY_KEY or v.get("symbol") == "Nifty 50":
                        nifty = t
                        continue
                    sym = rev.get(key)
                    if not sym:
                        continue
                    tt = _ist_from_ms(t["ltt"]) if t.get("ltt") else now
                    prv = None
                    if t.get("vtt") and avg.get(sym) and tt.date() == now.date():
                        mm = int(np.clip(minutes_since_open(tt), 1, 375))
                        prv = t["vtt"] / (avg[sym] * max(float(curve[mm]), 0.02))
                    rows[sym] = _row(t, tt, prv, "Upstox REST quote", [])
                    ticks[sym] = t
                if not nifty.get("ltp"):
                    nifty = nse_nifty() or {}
                self.quote_cache = {"at": time.time(), "rows": rows, "nifty": nifty, "error": None,
                                    "source": "Upstox REST quotes", "ticks": ticks, "tick_source": "Upstox REST quote"}
            except Exception as exc:  # noqa: BLE001
                self.quote_cache = {**qc, "at": time.time(), "error": str(exc)[:160], "source": "Upstox REST quotes"}
        if not self.quote_cache.get("rows") or self.quote_cache.get("error"):
            # backup: Yahoo Finance when Upstox fails (token expired, Upstox down)
            err = self.quote_cache.get("error") or "no prices"
            self._yahoo_quotes(now)
            self.quote_cache["source"] = "Yahoo Finance as backup (Upstox: " + str(err)[:80] + ")"

    def status(self) -> dict:
        s = self.settings()
        alerts = []
        p = s.data_dir / "alerts_log.csv"
        if p.exists():
            try:
                df = pd.read_csv(p).tail(40).iloc[::-1]
                keep = ["time_ist", "symbol", "type", "ltp", "trigger", "entry", "stop", "t1", "t2", "rr", "qty",
                        "score", "verdict", "plan_allowed", "regime", "data_source", "message", "outcome"]
                alerts = [clean({k: r.get(k) for k in keep}) for r in df.to_dict("records")]
            except Exception as exc:  # noqa: BLE001
                log.warning("alerts log unreadable: %s", exc)
        with self.lock:
            notes = list(self.notes)[-12:]
        return {"phase": self.phase, "busy": self.busy, "notes": notes, "token": self.token_state["msg"],
                "price_mode": self.price_mode(), "backtest_running": self.backtest_running,
                "token_ok": self.token_state["ok"], "snapshot_version": self.snapshot_version,
                "telegram": "telegram" in s["alerts"]["channels"], "alerts": alerts}

    # ------------------------------------------------------------ messages
    def _send(self, text: str) -> None:
        try:
            from smart_money.alerts import Alerter
            Alerter(self.settings()).send(text)
        except Exception as exc:  # noqa: BLE001
            log.warning("send failed: %s", exc)

    def _send_summary(self, snap: dict) -> None:
        if "telegram" not in self.settings()["alerts"]["channels"]:
            return
        def names(k):
            return ", ".join(x["symbol"] for x in snap["stocks"] if k in x["lists"])[:300] or "none"
        pb = [x for x in snap["stocks"] if x.get("pb")]
        pbl = "\n".join(f"{x['symbol']}: buy above {x['pb']['trigger']}, stop {x['pb']['stop']}, target {x['pb']['t1']}"
                        for x in pb[:12]) or ("none (market is not RISK-ON)" if snap["regime"] != "RISK-ON" else "none")
        self._send(f"Evening scan {snap['eod_date']} (end-of-day data) | market {snap['regime']}\n"
                   f"Pullback buys for the next session (rules v2):\n{pbl}\n"
                   "Research only - you decide and place any order yourself.")


# ---------------------------------------------------------------- snapshot builder
def build_snapshot(s, res: dict, fetch_status: dict) -> dict:
    sc = res["scored"]
    wl = {}
    wp = s.data_dir / "watchlist_latest.json"
    if wp.exists():
        wl = {x["symbol"]: x for x in json.loads(wp.read_text()).get("stocks", [])}
    lists = {k: list(res[k]["symbol"].head(40)) for k in "ABCP" if k in res}
    lists.setdefault("P", [])
    pb_plans = {r["symbol"]: r["pb_plan"] for _, r in res["P"].iterrows()} if "P" in res and len(res["P"]) else {}
    top = list(sc[~sc["excluded"]].sort_values("score", ascending=False)["symbol"].head(40))
    pick = list(dict.fromkeys(lists["P"] + lists["C"] + lists["B"] + lists["A"] + top))
    stocks = []
    by_sym = sc.set_index("symbol", drop=False)
    for sym in pick:
        if sym not in by_sym.index:
            continue
        r = by_sym.loc[sym]
        if isinstance(r, pd.DataFrame):
            r = r.iloc[0]
        sj = stock_json(r, res, wl.get(sym), [k for k in "ABCP" if sym in lists[k]], sym in top,
                        float(s["scan"]["plan_min_score"]))
        if sym in pb_plans:
            sj["pb"] = _pb_json(pb_plans[sym], s)
        stocks.append(sj)
    reg = res.get("regime")
    sectors = []
    st = res.get("sectors")
    if st is not None and not st.empty:
        for ind, r in st.head(15).iterrows():
            sectors.append(clean({"sector": ind, "rank": r.get("rank"), "ret20": r.get("ret20"),
                                  "rs_vs_nifty": r.get("rs_vs_nifty"), "uptrend": r.get("uptrend"),
                                  "stocks": r.get("stocks")}))
    ev = res["evidence"]
    avoid = sc[sc["verdict"].isin(["OPERATOR TRAP", "DISTRIBUTION"])].sort_values("score")
    return clean({
        "eod_date": str(res["as_of"].date()),
        "generated_ist": res["generated_ist"].isoformat(timespec="seconds"),
        "regime": res["regime_label"],
        "regime_detail": {"nifty": reg.get("nifty"), "nifty_sma50": reg.get("nifty_sma50"),
                          "nifty_chg_pct": res.get("nifty_chg_pct"),
                          "breadth_pct": reg.get("breadth_pct")} if reg is not None else None,
        "universe": (res.get("info") or {}).get("universe"),
        "scored_count": int(len(sc)),
        "counts": {k: int(len(res[k])) for k in "ABCP" if k in res},
        "rules": {"name": pullback_rules_name(), "designed_until": pullback_designed_until()},
        "price_source": fetch_status.get("price_source", "NSE archives"),
        "data": {
            "delivery": bool(sc["deliv_pct"].notna().any()) if "deliv_pct" in sc else False,
            "bulk_block_deals": bool(ev.get("deals_available")),
            "insider": bool(ev.get("insider_available")),
            "fo_oi": bool(sc["fo_signal"].notna().any()) if "fo_signal" in sc else False,
            "fetch": {k: fetch_status.get(k) for k in ("fetched_at_ist", "bhavcopy_days", "fo_days", "nse_reachable",
                                                       "nifty500", "bulk_today", "block_today", "asm_gsm")},
        },
        "pattern_stats": res.get("pattern_stats"),
        "pattern_today": _pattern_today(sc),
        "plan_min": float(s["scan"]["plan_min_score"]),
        "capital": float(s["general"]["capital"]),
        "risk_pct": float(s["general"]["risk_per_trade_pct"]),
        "weights": s.weights,
        "lists": lists,
        "stocks": stocks,
        "sectors": sectors,
        "avoid": [{"symbol": r["symbol"], "verdict": r["verdict"], "score": r["score"],
                   "flags": list(r["red_flags"])[:3]} for _, r in avoid.head(15).iterrows()],
        "disclaimer": DISCLAIMER,
    })


def _pattern_today(sc: pd.DataFrame) -> dict:
    """Every liquid stock showing each pattern on the scan day (40 per pattern at most)."""
    from smart_money.patterns import ORDER
    out = {}
    ok = sc[~sc["excluded"]] if "excluded" in sc else sc
    for k in ORDER:
        c = f"pat_{k}"
        if c not in ok:
            continue
        rows = ok[ok[c].fillna(False).astype(bool)].sort_values("score", ascending=False).head(40)
        out[k] = [{"symbol": r["symbol"], "close": clean(r.get("close")), "chg_pct": clean(r.get("chg_pct")),
                   "score": clean(r.get("score")), "rvol": clean(r.get("rvol"))} for _, r in rows.iterrows()]
    return out


def _patterns(r) -> list[dict]:
    try:
        from smart_money.patterns import names_for_row
        return names_for_row(r)
    except Exception:  # noqa: BLE001
        return []


def pullback_rules_name() -> str:
    from smart_money.pullback import NAME
    return NAME


def pullback_designed_until() -> str:
    from smart_money.pullback import DESIGNED_UNTIL
    return DESIGNED_UNTIL


def _pb_json(p: dict, s) -> dict:
    import math
    capital = float(s["general"]["capital"])
    risk_amt = capital * float(s["general"]["risk_per_trade_pct"]) / 100
    risk = p["trigger"] - p["stop"]
    qty = math.floor(risk_amt / risk) if risk > 0 else 0
    qty = max(0, min(qty, math.floor(capital * float(s["general"]["max_position_pct"]) / 100 / p["trigger"])))
    return {**{k: p[k] for k in ("trigger", "stop", "t1", "chase_max", "risk_pct", "rr")}, "qty": qty,
            "risk_amount": round(qty * risk, 0)}


def stock_json(r: pd.Series, res: dict, live_item: dict | None, lists: list[str], top: bool,
               plan_min: float = 70.0) -> dict:
    ev = res["evidence"]
    sym = r["symbol"]
    confirmed = []
    de = ev["deals"].get(sym)
    if de:
        confirmed += de["lines"]
    ins = ev["insider"].get(sym)
    if ins:
        confirmed += ins["lines"]
    for key in ("shareholding", "mf"):
        h = ev[key].get(sym)
        if h:
            confirmed.append(h["line"])
    strong, missing = [], []
    for name, label in scoring.SIGNAL_LABELS.items():
        v = r.get(f"sig_{name}")
        if v is None:
            continue
        if pd.isna(v):
            missing.append(label)
        elif v >= 0.75:
            strong.append(label)
    pts = {c: r.get(f"pts_{c}") for c in scoring.CATEGORIES if f"pts_{c}" in r}
    plan = None
    if bool(r.get("plan_allowed")):
        z = r.get("entry_zone")
        plan = {"entry_zone": list(z) if isinstance(z, (list, tuple)) else None, "trigger": r.get("trigger"),
                "stop": r.get("stop"), "risk_pct": r.get("risk_pct"), "t1": r.get("t1"),
                "t1_source": r.get("t1_source"), "t2": r.get("t2"), "rr": r.get("rr"), "qty": r.get("qty"),
                "position_value": r.get("position_value"), "risk_amount": r.get("risk_amount")}
    why_no_plan = None
    if plan is None:
        why_no_plan = r.get("plan_note") or ""
        if (r.get("score") or 0) < plan_min:
            why_no_plan = f"score below {plan_min:g}" + (f"; {why_no_plan}" if why_no_plan else "")
        why_no_plan = why_no_plan or "verdict is not accumulation"
    li = live_item or {}
    return {
        "symbol": sym, "company": r.get("company"), "industry": r.get("industry"), "lists": lists, "top": top,
        "close": r.get("close"), "chg_pct": r.get("chg_pct"), "score": r.get("score"),
        "score_max": r.get("score_max_available"), "verdict": r.get("verdict"),
        "rvol": r.get("rvol"), "avg_volume": r.get("vol_avg"), "deliv_pct": r.get("deliv_pct"),
        "deliv_avg_pct": r.get("deliv_avg_pct"), "vwap": r.get("vwap"), "rsi": r.get("rsi14"),
        "ema20": r.get("ema20"), "ema50": r.get("ema50"), "sma200": r.get("sma200"),
        "ext_sma20_pct": r.get("ext_above_sma20_pct"), "rs20": r.get("rs20"),
        "rs_sector20": r.get("stock_vs_sector20"),
        "fo_signal": r.get("fo_signal") if isinstance(r.get("fo_signal"), str) else None,
        "oi_chg_pct": r.get("oi_chg_pct"), "support": r.get("support"), "resistance": r.get("resistance"),
        "breakout_eod": bool(r.get("breakout")), "dist_to_res_pct": r.get("dist_to_res_pct"),
        "trigger_live": li.get("trigger"), "atr": r.get("atr14"),
        "plan": plan, "why_no_plan": why_no_plan,
        "levels": {"trigger": r.get("trigger"), "stop": r.get("stop"), "t1": r.get("t1"), "t2": r.get("t2")},
        "confirmed": confirmed, "inferred": strong, "unavailable": missing,
        "flags": list(r.get("red_flags") or []), "points": pts,
        "patterns": _patterns(r),
    }


def backtest_json(res: dict) -> dict:
    tr = res["trades"]
    curve, trades = [], []
    if tr is not None and not tr.empty:
        closed = tr[~tr["outcome"].astype(str).str.startswith("OPEN")].sort_values("exit_date")
        cum = closed["r"].cumsum()
        curve = [[str(d), round(float(c), 2)] for d, c in zip(closed["exit_date"], cum)]
        keep = ["symbol", "signal_date", "entry_date", "entry", "stop", "t1", "exit_date", "exit", "outcome", "r",
                "ret_pct", "days", "score", "verdict", "regime"]
        trades = [{k: r.get(k) for k in keep} for r in tr.sort_values("entry_date", ascending=False).head(150).to_dict("records")]
    return clean({"start": res.get("start"), "end": res.get("end"), "overall": res.get("overall"),
                  "by_bucket": res.get("by_bucket"), "by_regime": res.get("by_regime"), "plan_min": res.get("plan_min"),
                  "baseline_fwd10_pct": res.get("baseline_fwd10_pct"), "universe": (res.get("info") or {}).get("universe"),
                  "deals_history_days": res.get("deals_history_days"), "curve": curve, "trades": trades,
                  "rules": res.get("rules"), "designed_until": res.get("designed_until"), "split": res.get("split"),
                  "old": res.get("old"), "made_ist": now_ist().isoformat(timespec="seconds")})


_NSE_NIFTY = {"fail_until": 0.0}


def nse_nifty() -> dict | None:
    """Nifty 50 from NSE's own index page (works when NSE lets this network in). Never raises."""
    if time.time() < _NSE_NIFTY["fail_until"]:
        return None
    try:
        import tempfile
        from smart_money.nse import NSEClient
        c = NSEClient(Path(tempfile.gettempdir()) / "nse_live")
        c.timeout = 10
        js = c.get_json("/api/allIndices")
        if not isinstance(js, dict):
            return None
        for row in js.get("data") or []:
            if str(row.get("index", "")).upper() == "NIFTY 50" and row.get("last"):
                ts = js.get("timestamp")
                t = None
                for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
                    try:
                        t = datetime.strptime(str(ts).strip(), fmt).isoformat(timespec="seconds")
                        break
                    except (TypeError, ValueError):
                        continue
                return {"ltp": float(row["last"]), "cp": float(row.get("previousClose") or 0) or None,
                        "chg_pct": float(row["percentChange"]) if row.get("percentChange") is not None else None,
                        "time": t, "source": "NSE"}
    except Exception as exc:  # noqa: BLE001
        log.warning("NSE Nifty quote failed: %s", exc)
    _NSE_NIFTY["fail_until"] = time.time() + 900     # don't keep knocking for 15 minutes
    return None


def liquid_universe_from_upstox(c, n: int = 500) -> list[str]:
    inst = c.instruments()
    keys = inst["instrument_key"].tolist()
    q = c.full_quotes(keys)
    val = []
    rev = dict(zip(inst["instrument_key"], inst["symbol"]))
    for key, v in q.items():
        px, vol = v.get("last_price") or 0, v.get("volume") or 0
        if key in rev and px >= 50:
            val.append((px * vol, rev[key]))
    val.sort(reverse=True)
    return [s for _, s in val[:n]]


def _row(L: dict, t: datetime, prv, source: str, alerted: list) -> dict:
    return clean({"ltp": L.get("ltp"), "chg_pct": _chg(L), "vwap": L.get("atp"), "vol": L.get("vtt"), "open": L.get("day_open"),
                  "high": L.get("day_high"), "low": L.get("day_low"), "pace": prv,
                  "time": t.isoformat(timespec="seconds") if t else None, "source": source, "alerts": alerted})


def _chg(L: dict):
    if L.get("ltp") and L.get("cp"):
        return (L["ltp"] / L["cp"] - 1) * 100
    return None


def _ist_from_ms(ms) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)


def _last_publishable_day(now: datetime) -> date:
    d = now.date() if now.hour * 60 + now.minute >= 19 * 60 + 10 else now.date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d
