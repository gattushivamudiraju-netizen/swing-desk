"""Live market monitor on the Upstox feed.

Watches the stocks from the latest evening scan and alerts when one breaks out
on strong volume. All prices in alerts are LIVE from Upstox with the tick time;
scores, delivery and deal evidence are from the last end-of-day scan (labelled).

Time windows (from your prompt):
  09:15-09:30 opening: direction only, breakouts are flagged "unconfirmed"
  09:30-15:00 breakout alerts need: price above trigger, above VWAP, projected
              volume >= 1.5x normal for this time of day, not more than 1 ATR past trigger
  15:00-15:30 closing confirmation for earlier breakouts still above trigger and VWAP
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from . import levels
from .alerts import Alerter, new_alert_id
from .nse import now_ist
from .upstox import UpstoxClient, UpstoxError, parse_feed_message, parse_quote

log = logging.getLogger(__name__)

OPEN = (9, 15)
CLOSE = (15, 30)
NIFTY_KEY = "NSE_INDEX|Nifty 50"


def minutes_since_open(t: datetime) -> float:
    return (t.hour * 60 + t.minute + t.second / 60) - (OPEN[0] * 60 + OPEN[1])


def default_volume_curve() -> np.ndarray:
    """Cumulative share of a day's volume done by each minute (U-shaped intraday activity)."""
    m = np.arange(376)
    w = 1 + 2.2 * np.exp(-m / 18) + 1.6 * np.exp(-(375 - m) / 22)
    c = np.cumsum(w)
    return c / c[-1]


def curve_from_candles(candles: pd.DataFrame) -> np.ndarray | None:
    """Build a stock's own cumulative-volume curve from past days of 5-minute candles."""
    if candles is None or candles.empty:
        return None
    c = candles.copy()
    ts = c["ts"].dt.tz_convert("Asia/Kolkata") if c["ts"].dt.tz is not None else c["ts"]
    c["day"] = ts.dt.date
    c["m"] = (ts.dt.hour * 60 + ts.dt.minute) - (9 * 60 + 15) + 5   # end of the 5-minute bar
    curves = []
    for _, d in c.groupby("day"):
        tot = d["volume"].sum()
        if tot <= 0 or len(d) < 60:
            continue
        cum = d.sort_values("m").assign(f=lambda x: x["volume"].cumsum() / tot)
        curves.append(np.interp(np.arange(376), cum["m"].clip(0, 375), cum["f"], left=0, right=1))
    if len(curves) < 3:
        return None
    return np.clip(np.median(np.vstack(curves), axis=0), 1e-3, 1)


@dataclass
class StockState:
    symbol: str
    key: str
    meta: dict
    curve: np.ndarray
    last: dict = field(default_factory=dict)
    alerted: set = field(default_factory=set)
    breakout_px: float | None = None


class LiveMonitor:
    def __init__(self, settings, client: UpstoxClient, alerter: Alerter | None = None, clock=now_ist):
        self.s = settings
        self.c = client
        self.alerter = alerter or Alerter(settings)
        self.clock = clock
        self.lcfg = settings["live"]
        self.lock = threading.Lock()
        self.stocks: dict[str, StockState] = {}
        self.nifty: dict = {}
        self.regime_eod = "UNKNOWN"
        self.nifty_sma50: float | None = None
        self.last_msg_at = 0.0
        self.state_path = settings.data_dir / "live_state.json"
        self.status_path = settings.reports_dir / "live_status.html"
        self.open_alerts: list[dict] = []

    # ---------------------------------------------------------------- setup
    def load(self, use_own_curves: bool = True) -> None:
        wl_path = self.s.data_dir / "watchlist_latest.json"
        if not wl_path.exists():
            raise FileNotFoundError("No watchlist yet. Run the evening scan first: python -m smart_money scan")
        wl = json.loads(wl_path.read_text())
        self.eod_date = wl["eod_date"]
        self.regime_eod = wl.get("regime", "UNKNOWN")
        reg = self._eod_regime_numbers()
        self.nifty_sma50 = reg
        syms = [x["symbol"] for x in wl["stocks"]][: int(self.lcfg["max_symbols"])]
        keys = self.c.keys_for(syms)
        missing = sorted(set(syms) - set(keys))
        if missing:
            log.warning("No Upstox instrument key for: %s", ", ".join(missing))
        default = default_volume_curve()
        for item in wl["stocks"]:
            sym = item["symbol"]
            if sym not in keys:
                continue
            curve = None
            if use_own_curves:
                try:
                    end = date.today() - timedelta(days=1)
                    curve = curve_from_candles(self.c.minute_candles(keys[sym], 5, end - timedelta(days=20), end))
                except (UpstoxError, Exception) as exc:  # noqa: BLE001
                    log.debug("volume curve %s: %s", sym, exc)
            self.stocks[sym] = StockState(sym, keys[sym], item, curve if curve is not None else default)
        if self.lcfg.get("radar", True):
            rad = [x for x in wl.get("radar", []) if x["symbol"] not in self.stocks]
            rkeys = self.c.keys_for([x["symbol"] for x in rad])
            for item in rad:
                if item["symbol"] in rkeys:
                    self.stocks[item["symbol"]] = StockState(item["symbol"], rkeys[item["symbol"]],
                                                             {**item, "radar": True}, default)
        self._restore_state()
        self._load_open_alerts()
        log.info("Watching %d stocks from the %s scan (regime at close: %s)", len(self.stocks), self.eod_date, self.regime_eod)

    def _eod_regime_numbers(self) -> float | None:
        try:
            from .data import load_index_panel
            from .scanner import nifty_series
            n = nifty_series(load_index_panel(self.s))
            return float(n.rolling(50).mean().iloc[-1]) if n is not None and len(n) >= 50 else None
        except Exception:  # noqa: BLE001
            return None

    def _restore_state(self) -> None:
        if not self.state_path.exists():
            return
        st = json.loads(self.state_path.read_text())
        if st.get("date") != str(self.clock().date()):
            return
        for sym, kinds in st.get("alerted", {}).items():
            if sym in self.stocks:
                self.stocks[sym].alerted = set(kinds)
                self.stocks[sym].breakout_px = st.get("breakout_px", {}).get(sym)

    def _save_state(self) -> None:
        st = {"date": str(self.clock().date()),
              "alerted": {s: sorted(x.alerted) for s, x in self.stocks.items() if x.alerted},
              "breakout_px": {s: x.breakout_px for s, x in self.stocks.items() if x.breakout_px}}
        self.state_path.write_text(json.dumps(st))

    def _load_open_alerts(self) -> None:
        """Earlier breakout alerts still open: watch them for stop / target hits."""
        p = self.alerter.log_path
        if not p.exists():
            return
        df = pd.read_csv(p)
        df = df[(df["type"] == "BREAKOUT") & (df["plan_allowed"].astype(str) == "True")]
        df = df[df["outcome"].fillna("OPEN").isin(["OPEN", ""])]
        self.open_alerts = df.to_dict("records")
        extra = sorted({a["symbol"] for a in self.open_alerts} - set(self.stocks))
        if extra:
            for sym, key in self.c.keys_for(extra).items():
                self.stocks[sym] = StockState(sym, key, {"symbol": sym, "score": 0, "trigger": None,
                                                         "plan_allowed": False, "reasons": [], "flags": []},
                                              default_volume_curve())

    # ---------------------------------------------------------------- ticks
    def on_message(self, msg: dict) -> None:
        self.last_msg_at = time.time()
        ticks = parse_feed_message(msg)
        if ticks:
            self.process(ticks, source="LIVE Upstox feed")

    def process(self, ticks: list[dict], source: str) -> None:
        with self.lock:
            by_key = {s.key: s for s in self.stocks.values()}
            for t in ticks:
                if t["key"] == NIFTY_KEY:
                    self.nifty = t
                    continue
                st = by_key.get(t["key"])
                if st is None:
                    continue
                st.last.update({k: v for k, v in t.items() if v is not None})
                st.last["source"] = source
                st.last["recv"] = self.clock()
                self.evaluate(st)

    def live_regime(self) -> str:
        """End-of-day regime adjusted by where Nifty trades right now."""
        ltp, cp = self.nifty.get("ltp"), self.nifty.get("cp")
        lab = self.regime_eod
        if ltp and self.nifty_sma50:
            if ltp < self.nifty_sma50 and lab == "RISK-ON":
                lab = "CAUTION"
        if ltp and cp and (ltp / cp - 1) * 100 <= -1.0:
            lab = "RISK-OFF" if lab != "RISK-ON" else "CAUTION"
        return lab

    def tick_time(self, st: StockState) -> datetime:
        ltt = st.last.get("ltt")
        if ltt:
            return datetime.fromtimestamp(ltt / 1000, timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)
        return st.last.get("recv") or self.clock()

    def projected_rvol(self, st: StockState, t: datetime) -> float | None:
        vtt, avg = st.last.get("vtt"), st.meta.get("avg_volume")
        if not vtt or not avg:
            return None
        m = int(np.clip(minutes_since_open(t), 1, 375))
        frac = max(float(st.curve[m]), 0.02)
        return vtt / (avg * frac)

    def evaluate(self, st: StockState) -> None:
        L = st.last
        ltp, vwap = L.get("ltp"), L.get("atp")
        if not ltp:
            return
        t = self.tick_time(st)
        if t.date() != self.clock().date():
            return   # last trade is from an earlier session (holiday / pre-open): never alert on stale prices
        mins = minutes_since_open(t)
        if mins < 0 or mins > 375:
            return
        self._check_open_alerts(st, ltp, t)
        meta = st.meta
        if meta.get("radar"):
            self._radar(st, ltp, vwap, t, mins)
            return
        trig, atr = meta.get("trigger"), meta.get("atr")
        if not trig or not atr:
            return
        prv = self.projected_rvol(st, t)
        regime = self.live_regime()
        chase_lim = trig + float(self.lcfg["max_chase_atr"]) * atr
        min_rvol = float(self.lcfg["min_projected_rvol"])

        if ltp >= trig * (1 - float(self.lcfg["near_trigger_pct"]) / 100) and ltp < trig and not ({"NEAR", "BREAKOUT"} & st.alerted) \
                and mins >= 15 and (prv or 0) >= 1.0:
            self._alert(st, "NEAR", t, ltp, vwap, prv, regime,
                        f"{st.symbol} is within {(1 - ltp / trig) * 100:.1f}% of its trigger {trig:.2f}")

        if ltp >= trig and "BREAKOUT" not in st.alerted:
            if mins < 15:
                if "EARLY" not in st.alerted:
                    self._alert(st, "EARLY", t, ltp, vwap, prv, regime,
                                f"{st.symbol} is above its trigger in the opening 15 minutes - unconfirmed, wait for 9:30")
            elif ltp > chase_lim:
                if "EXTENDED" not in st.alerted:
                    self._alert(st, "EXTENDED", t, ltp, vwap, prv, regime,
                                f"{st.symbol} ran {(ltp - trig) / atr:.1f} ATR past the trigger - don't chase, wait for a pullback")
            elif (prv or 0) >= min_rvol and (vwap is None or ltp >= vwap):
                if regime == "RISK-OFF" and self.s["regime"]["pause_alerts_in_risk_off"]:
                    log.info("%s breakout skipped: market RISK-OFF and alerts paused", st.symbol)
                else:
                    st.breakout_px = ltp
                    self._alert(st, "BREAKOUT", t, ltp, vwap, prv, regime, None)

        if "BREAKOUT" in st.alerted and "FAILED" not in st.alerted and st.breakout_px:
            if ltp < trig * 0.995 or (vwap and ltp < vwap and ltp < trig):
                self._alert(st, "FAILED", t, ltp, vwap, prv, regime,
                            f"{st.symbol} fell back below the breakout level {trig:.2f} - breakout failing")

        if mins >= 345 and "BREAKOUT" in st.alerted and "CLOSE_CONFIRM" not in st.alerted and "FAILED" not in st.alerted:
            if ltp >= trig and (vwap is None or ltp >= vwap):
                self._alert(st, "CLOSE_CONFIRM", t, ltp, vwap, prv, regime,
                            f"{st.symbol} is holding above the breakout level and VWAP into the close")

    def _radar(self, st: StockState, ltp: float, vwap, t: datetime, mins: float) -> None:
        """Stocks outside the watchlist: alert once on a strong live volume surge with price strength."""
        if "RADAR" in st.alerted or mins < 30:
            return
        cp, hi = st.last.get("cp"), st.last.get("day_high")
        prv = self.projected_rvol(st, t)
        if not cp or prv is None:
            return
        chg = (ltp / cp - 1) * 100
        if prv >= float(self.lcfg["radar_min_pace"]) and chg >= float(self.lcfg["radar_min_chg_pct"]) \
                and (vwap is None or ltp > vwap) and (hi is None or ltp >= hi * 0.99):
            self._alert(st, "RADAR", t, ltp, vwap, prv, self.live_regime(),
                        f"{st.symbol} live volume surge: {prv:.1f}x normal pace, {chg:+.1f}% today, above VWAP, near day high. "
                        f"Not on tonight's watchlist (EOD score {st.meta.get('score')}, {st.meta.get('verdict')}). "
                        f"Unconfirmed: delivery and deal data only come after the close - check before acting")

    def _check_open_alerts(self, st: StockState, ltp: float, t: datetime) -> None:
        for a in self.open_alerts:
            if a["symbol"] != st.symbol or a.get("_done"):
                continue
            if str(a.get("date")) == str(t.date()):
                continue  # same-day alert, handled by the breakout logic
            kind = None
            if ltp <= float(a["stop"]):
                kind, txt = "STOP_HIT", f"{st.symbol} touched the stop-loss {a['stop']} from the {a['date']} alert"
            elif ltp >= float(a["t1"]):
                kind, txt = "T1_HIT", f"{st.symbol} reached Target 1 {a['t1']} from the {a['date']} alert"
            if kind and kind not in st.alerted:
                a["_done"] = True
                self._alert(st, kind, t, ltp, st.last.get("atp"), None, self.live_regime(), txt)

    # ---------------------------------------------------------------- alerts
    def _alert(self, st: StockState, kind: str, t: datetime, ltp: float, vwap, prv, regime: str, text: str | None):
        st.alerted.add(kind)
        meta = st.meta
        src = st.last.get("source", "LIVE")
        stamp = f"{t:%d-%b %H:%M:%S} IST ({src})"
        rec = {"alert_id": new_alert_id(st.symbol, kind, t), "time_ist": t.isoformat(timespec="seconds"),
               "date": str(t.date()), "symbol": st.symbol, "type": kind, "ltp": round(ltp, 2),
               "vwap": round(vwap, 2) if vwap else "", "proj_rvol": round(prv, 2) if prv else "",
               "trigger": meta.get("trigger"), "score": meta.get("score"), "verdict": meta.get("verdict"),
               "regime": regime, "data_source": src, "plan_allowed": False, "outcome": ""}
        if kind == "BREAKOUT":
            row = pd.Series({"resistance": meta.get("resistance"), "atr14": meta.get("atr"), "close": ltp,
                             "breakout": True, "low10": meta.get("low10"), "high250": meta.get("high250"),
                             "low20": meta.get("low20")})
            scfg = {**self.s["scan"], "max_chase_atr_eod": self.lcfg["max_chase_atr"]}
            p = levels.plan_for_row(row, self.s["general"], scfg, float(self.lcfg["breakout_buffer_pct"]))
            allowed = bool(p.get("plan_ok")) and float(meta.get("score") or 0) >= float(self.s["scan"]["plan_min_score"])
            rec.update({"entry": p.get("entry"), "stop": p.get("stop"), "t1": p.get("t1"), "t2": p.get("t2"),
                        "rr": p.get("rr"), "qty": p.get("qty"), "plan_allowed": allowed,
                        "outcome": "OPEN" if allowed else ""})
            lines = [f"BREAKOUT {st.symbol} @ Rs {ltp:.2f}  [{stamp}]",
                     f"Above trigger {meta.get('trigger')} | VWAP {vwap:.2f}" if vwap else f"Above trigger {meta.get('trigger')}",
                     f"Volume pace {prv:.1f}x normal for this time" if prv else "Volume pace: DATA UNAVAILABLE",
                     f"Score {meta.get('score')}/100 {meta.get('verdict')} (end-of-day scan {self.eod_date})"]
            if allowed:
                z = p["entry_zone"]
                lines += [f"Entry zone {z[0]} - {z[1]} | Stop {p['stop']} ({p['risk_pct']}%)",
                          f"T1 {p['t1']} | T2 {p['t2']} | R:R 1:{p['rr']}",
                          f"Qty for 1% risk: {p['qty']} (~Rs {p['position_value']:,.0f})"]
            else:
                why = p.get("plan_note") or f"score below {self.s['scan']['plan_min_score']}"
                lines.append(f"WATCH ONLY - no trade plan ({why})")
            if regime in ("RISK-OFF", "CAUTION"):
                lines.append(f"Market {regime}: consider half size or skipping")
            if meta.get("reasons"):
                lines.append("Why: " + ", ".join(meta["reasons"][:4]))
            if meta.get("flags"):
                lines.append("Watch out: " + "; ".join(meta["flags"][:3]))
            lines.append("Alert only - you decide and place any order yourself.")
            text = "\n".join(lines)
        else:
            text = f"{kind.replace('_', ' ')}: {text}\nLTP Rs {ltp:.2f} [{stamp}]"
        self.alerter.send(text, rec)
        self._save_state()

    # ---------------------------------------------------------------- status page
    def write_status(self) -> None:
        now = self.clock()
        rows = []
        with self.lock:
            for s in self.stocks.values():
                if s.meta.get("radar") and "RADAR" not in s.alerted:
                    continue
                L = s.last
                t = self.tick_time(s) if L.get("ltp") else None
                prv = self.projected_rvol(s, t) if t else None
                trig = s.meta.get("trigger")
                rows.append({"symbol": s.symbol, "ltp": L.get("ltp"), "chg%": _chg(L), "vwap": L.get("atp"),
                             "trigger": trig, "to_trigger%": (trig / L["ltp"] - 1) * 100 if trig and L.get("ltp") else None,
                             "vol_pace": prv, "score(EOD)": s.meta.get("score"), "alerts": ",".join(sorted(s.alerted)),
                             "last_tick": f"{t:%H:%M:%S}" if t else "no data", "source": L.get("source", "")})
        df = pd.DataFrame(rows)
        if not df.empty:
            df = df.sort_values("to_trigger%", na_position="last")
        nifty = self.nifty.get("ltp")
        head = (f"<h2>Live monitor - {now:%d-%b-%Y %H:%M:%S} IST</h2><p>Market regime now: <b>{self.live_regime()}</b>"
                f" | Nifty 50 {nifty if nifty else 'no tick yet'} | Watchlist from end-of-day scan {self.eod_date}."
                f" Prices are LIVE from Upstox with the time of the last tick; scores are end-of-day.</p>")
        html = ("<!DOCTYPE html><html><head><meta charset='utf-8'><meta http-equiv='refresh' content='15'>"
                "<style>body{font-family:system-ui;padding:12px}table{border-collapse:collapse;font-size:14px}"
                "td,th{border:1px solid #ccc;padding:3px 8px}</style></head><body>" + head +
                df.to_html(index=False, float_format=lambda x: f"{x:,.2f}", na_rep="-") + "</body></html>")
        self.status_path.write_text(html, encoding="utf-8")

    # ---------------------------------------------------------------- run
    def run_stream(self, stop_at: tuple[int, int] = CLOSE) -> None:
        from .feed import FeedClient
        keys = [s.key for s in self.stocks.values()] + [NIFTY_KEY]
        fc = FeedClient(self.c, keys, self.on_message, mode="full")
        fc.start()
        self.last_msg_at = time.time()
        try:
            self._loop(stop_at, fallback=True)
        finally:
            fc.stop()

    def run_poll(self, stop_at: tuple[int, int] = CLOSE) -> None:
        self._loop(stop_at, fallback=False, poll=True)

    def _loop(self, stop_at, fallback: bool, poll: bool = False) -> None:
        keys = [s.key for s in self.stocks.values()] + [NIFTY_KEY]
        every = int(self.lcfg["poll_seconds"])
        last_status = 0.0
        while True:
            now = self.clock()
            if (now.hour, now.minute) >= stop_at:
                log.info("Market closed - live monitor stopping")
                break
            stale = time.time() - self.last_msg_at > 90
            in_session = (now.hour, now.minute) >= OPEN
            if poll or (fallback and stale and in_session):
                if not poll:
                    log.warning("No feed messages for 90 s - using REST quotes until the feed recovers")
                try:
                    q = self.c.full_quotes(keys)
                    ticks = []
                    for key, v in q.items():
                        k = key if "|" in key else next((x for x in keys if x.split("|")[-1] == key), key)
                        ticks.append(parse_quote(k, v))
                    self.process(ticks, source="POLL Upstox REST quote")
                except UpstoxError as exc:
                    log.error("%s", exc)
                time.sleep(every)
            else:
                time.sleep(2)
            if time.time() - last_status > 15:
                self.write_status()
                last_status = time.time()
        self.write_status()


def _chg(L: dict):
    if L.get("ltp") and L.get("cp"):
        return (L["ltp"] / L["cp"] - 1) * 100
    return None
