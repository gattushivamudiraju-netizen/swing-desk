"""Offline tests: python -m pytest -q   (no network, no Upstox token needed)."""
from __future__ import annotations

import io
import json
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from synth import make_dataset  # noqa: E402

from smart_money import feed, levels  # noqa: E402
from smart_money.alerts import Alerter  # noqa: E402
from smart_money.config import WEIGHT_SCHEMES, load_settings  # noqa: E402
from smart_money.features import add_features  # noqa: E402
from smart_money.nse import parse_bhavdata_full, parse_fo_udiff  # noqa: E402
from smart_money.upstox import parse_feed_message, parse_quote  # noqa: E402


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("sm")
    days, syms = make_dataset(root)
    s = load_settings(root)
    from smart_money.scanner import run_scan
    res = run_scan(s)
    return root, s, res, days


def test_weights_total_100():
    for name, w in WEIGHT_SCHEMES.items():
        assert abs(sum(w.values()) - 100) < 1e-9, name


def test_parse_bhavdata_handles_spaces_and_dashes():
    raw = (b"SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, "
           b"AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
           b"ABC, EQ, 17-Dec-2026, 100, 101, 105, 99, 104, 104.5, 102.3, 10000, 10.23, 50, 6000, 60.00\n"
           b"XYZ, BE, 17-Dec-2026, 10, 10, 10, 10, 10, 10, 10, 100, 0.01, 2, -, -\n")
    df = parse_bhavdata_full(raw)
    assert list(df["symbol"]) == ["ABC", "XYZ"]
    assert df.iloc[0]["deliv_pct"] == 60.0 and df.iloc[0]["vwap"] == 102.3
    assert np.isnan(df.iloc[1]["deliv_pct"])
    assert df.iloc[0]["date"] == pd.Timestamp("2026-12-17")


def test_parse_fo_udiff_sums_stock_futures_only():
    rows = pd.DataFrame([
        {"TradDt": "2026-12-17", "FinInstrmTp": "STF", "TckrSymb": "ABC", "XpryDt": "2026-12-30",
         "OpnIntrst": 100, "ChngInOpnIntrst": 10, "ClsPric": 101, "UndrlygPric": 100},
        {"TradDt": "2026-12-17", "FinInstrmTp": "STF", "TckrSymb": "ABC", "XpryDt": "2027-01-27",
         "OpnIntrst": 50, "ChngInOpnIntrst": 5, "ClsPric": 102, "UndrlygPric": 100},
        {"TradDt": "2026-12-17", "FinInstrmTp": "STO", "TckrSymb": "ABC", "XpryDt": "2026-12-30",
         "OpnIntrst": 999, "ChngInOpnIntrst": 9, "ClsPric": 5, "UndrlygPric": 100}])
    zb = io.BytesIO()
    with zipfile.ZipFile(zb, "w") as z:
        z.writestr("x.csv", rows.to_csv(index=False))
    fo = parse_fo_udiff(zb.getvalue())
    assert fo.iloc[0]["fut_oi"] == 150
    assert round(fo.iloc[0]["premium_pct"], 2) == 1.0   # near month only


def test_features_have_no_lookahead(env):
    """Values on a past date must be identical whether or not later days exist."""
    root, s, _, days = env
    from smart_money.scanner import prepare_panel
    panel, _, nifty, _ = prepare_panel(s)
    full = add_features(panel, nifty, s["scan"])
    cut_date = pd.Timestamp(days[-40])
    cut = add_features(panel[panel["date"] <= cut_date], nifty[nifty.index <= cut_date], s["scan"])
    cols = ["rvol", "rsi14", "atr14", "ema20", "obv_slope20", "resistance", "deliv_avg_pct", "rs20", "sector_rank"]
    a = full[full["date"] == cut_date].set_index("symbol")[cols].sort_index()
    b = cut[cut["date"] == cut_date].set_index("symbol")[cols].sort_index()
    pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-9)


def test_scores_bounded_and_missing_data_gives_no_points(env):
    _, s, res, _ = env
    sc = res["scored"]
    assert sc["score"].between(0, 100).all()
    assert (sc["score"] <= sc["score_max_available"] + 1e-6).all()
    # no fundamentals file -> that category scores 0
    assert (sc["pts_fundamentals"] == 0).all()


def test_planted_patterns(env):
    _, s, res, _ = env
    sc = res["scored"].set_index("symbol")
    assert "ACCUM" in set(res["C"]["symbol"]), "accumulation + breakout stock should be in Watchlist C"
    assert "ACCUM" in set(res["A"]["symbol"]), "mutual fund bulk buy should put it in Watchlist A"
    assert sc.loc["ACCUM", "verdict"] in ("STRONG ACCUMULATION", "EARLY ACCUMULATION")
    assert sc.loc["TRAPCO", "verdict"] == "OPERATOR TRAP"
    assert sc.loc["DISTCO", "verdict"] == "DISTRIBUTION"
    assert any("NARROW CIRCUIT" in f for f in sc.loc["DISTCO", "red_flags"])
    assert "TTOCO" not in sc.index, "trade-to-trade (BE series) must be excluded"


def test_plan_sizing_and_reward_risk():
    r = pd.Series({"resistance": 100.0, "atr14": 2.0, "close": 98.0, "breakout": False,
                   "low10": 95.0, "high250": 130.0, "low20": 92.0})
    g = {"capital": 500000, "risk_per_trade_pct": 1.0, "max_position_pct": 20.0, "min_reward_risk": 2.0}
    p = levels.plan_for_row(r, g, {"max_stop_pct": 8.0})
    assert p["plan_ok"]
    assert p["entry"] == 100.2 and p["stop"] < p["entry"]
    risk = p["entry"] - p["stop"]
    assert p["qty"] * risk <= 5000 + risk          # 1% of capital
    assert p["qty"] * p["entry"] <= 100000 + p["entry"]  # 20% cap
    assert p["rr"] >= 2
    # overhead resistance too close -> rejected
    p2 = levels.plan_for_row(r.copy().replace({130.0: 103.0}), g, {"max_stop_pct": 8.0})
    assert not p2["plan_ok"] and "Reward:risk" in p2["plan_note"]


def test_reports_written(env):
    _, s, res, _ = env
    for k in ("A", "B", "C", "md", "html", "all"):
        assert Path(res["paths"][k]).exists()
    md = Path(res["paths"]["md"]).read_text()
    assert "not investment advice" in md and "DATA UNAVAILABLE" in md
    wl = json.loads((s.data_dir / "watchlist_latest.json").read_text())
    acc = [x for x in wl["stocks"] if x["symbol"] == "ACCUM"][0]
    assert acc["trigger"] > acc["eod_close"], "after an EOD breakout, the live trigger moves to the breakout-day high"


def test_feed_protobuf_roundtrip():
    C = feed.feed_response_class()
    m = C()
    f = m.feeds["NSE_EQ|INE1"]
    f.fullFeed.marketFF.ltpc.ltp = 101.5
    f.fullFeed.marketFF.ltpc.cp = 100
    f.fullFeed.marketFF.ltpc.ltt = 1766040000000
    f.fullFeed.marketFF.atp = 100.9
    f.fullFeed.marketFF.vtt = 123456
    ticks = parse_feed_message(feed.decode(m.SerializeToString()))
    assert ticks[0]["ltp"] == 101.5 and ticks[0]["vtt"] == 123456 and ticks[0]["atp"] == 100.9
    assert json.loads(feed.subscribe_request(["A"]))["data"]["mode"] == "full"
    q = parse_quote("NSE_EQ|INE1", {"last_price": 10, "net_change": 1, "volume": 5, "average_price": 9.5,
                                     "ohlc": {"open": 9, "high": 10.5, "low": 8.8}})
    assert q["cp"] == 9 and q["vtt"] == 5


def test_live_day_simulation(env, tmp_path):
    root, s, res, days = env
    from smart_money.live import LiveMonitor
    (s.data_dir / "alerts_log.csv").unlink(missing_ok=True)
    (s.data_dir / "live_state.json").unlink(missing_ok=True)

    class Fake:
        token = "x"

        def keys_for(self, syms):
            return {x: f"NSE_EQ|{x}" for x in syms}

        def minute_candles(self, *a):
            raise RuntimeError("offline")

    clock = {"t": datetime(2026, 12, 18, 9, 16)}
    m = LiveMonitor(s, Fake(), Alerter(s), clock=lambda: clock["t"])
    m.load()
    meta = m.stocks["ACCUM"].meta
    trig, av = meta["trigger"], meta["avg_volume"]

    def tick(t, px, vol, vwap):
        clock["t"] = t
        ms = int((t - datetime(1970, 1, 1) - timedelta(hours=5, minutes=30)).total_seconds() * 1000)
        m.process([{"key": "NSE_EQ|ACCUM", "ltp": px, "cp": trig * 0.98, "ltt": ms, "atp": vwap, "vtt": vol}], "test")

    tick(datetime(2026, 12, 18, 10, 30), trig * 1.002, av * 0.7, trig * 0.995)
    tick(datetime(2026, 12, 18, 10, 31), trig * 1.004, av * 0.72, trig * 0.995)   # no duplicate
    tick(datetime(2026, 12, 18, 11, 30), trig * 0.990, av * 0.8, trig * 0.996)
    log = pd.read_csv(s.data_dir / "alerts_log.csv")
    assert list(log["type"]) == ["BREAKOUT", "FAILED"]
    assert log.iloc[0]["outcome"] == "OPEN"
    # low volume breakout must not alert
    st = m.stocks["ACCUM"]
    st.alerted.clear()
    tick(datetime(2026, 12, 18, 12, 0), trig * 1.003, av * 0.1, trig * 0.99)
    assert "BREAKOUT" not in st.alerted
    # radar: a stock outside the watchlist surging on volume
    radar = [x for x in m.stocks.values() if x.meta.get("radar")]
    assert radar, "radar stocks should be loaded"
    r = radar[0]
    av2 = r.meta["avg_volume"]
    clock["t"] = datetime(2026, 12, 18, 11, 0)
    ms = int((clock["t"] - datetime(1970, 1, 1) - timedelta(hours=5, minutes=30)).total_seconds() * 1000)
    m.process([{"key": r.key, "ltp": 103, "cp": 100, "ltt": ms, "atp": 101, "vtt": av2 * 2.5, "day_high": 103.2}], "test")
    assert "RADAR" in r.alerted
    m.write_status()
    assert (s.reports_dir / "live_status.html").exists()


def test_outcome_tracker(env):
    root, s, res, days = env
    from smart_money.tracker import update_outcomes
    path = s.data_dir / "alerts_log.csv"
    pd.DataFrame([{"alert_id": "x", "date": "2026-01-05", "symbol": "ZZZ", "type": "BREAKOUT", "entry": 100,
                   "stop": 95, "t1": 110, "t2": 115, "plan_allowed": True, "outcome": "OPEN"}]).to_csv(path, index=False)
    panel = pd.DataFrame({"symbol": "ZZZ", "series": "EQ",
                          "date": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"]),
                          "open": [100, 101, 106], "high": [101, 104, 111], "low": [99, 98, 105],
                          "close": [100.5, 103, 110]})
    out = update_outcomes(s, panel)
    assert out.iloc[0]["outcome"] == "T1" and float(out.iloc[0]["r_multiple"]) == 2.0


def test_backtest_runs(env):
    root, s, res, days = env
    from smart_money.backtest import run_backtest
    r = run_backtest(s)
    assert Path(r["paths"]["md"]).exists()
    t = r["trades"]
    if not t.empty:
        assert (pd.to_datetime(t["entry_date"]) > pd.to_datetime(t["signal_date"])).all(), "entry must be after the signal"


def test_secrets_not_in_reports(env, monkeypatch):
    root, s, res, days = env
    monkeypatch.setenv("UPSTOX_ACCESS_TOKEN", "SECRET_TOKEN_123")
    for p in Path(root / "reports").rglob("*"):
        if p.is_file():
            assert "SECRET_TOKEN_123" not in p.read_text(errors="ignore")


class _Resp:
    def __init__(self, data, code=200):
        self._d, self.status_code, self.text = data, code, json.dumps(data)

    def json(self):
        return self._d


def test_upstox_client_parsing(tmp_path, monkeypatch):
    import gzip
    from smart_money.upstox import UpstoxClient, build_panel_from_upstox
    c = UpstoxClient("tok", tmp_path)
    inst = [{"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "ABC", "instrument_key": "NSE_EQ|INE1",
             "name": "ABC LTD", "isin": "INE1"},
            {"segment": "NSE_FO", "instrument_type": "FUT", "trading_symbol": "ABC FUT", "instrument_key": "NSE_FO|1",
             "name": "ABC", "isin": ""}]
    (tmp_path / "upstox_NSE.json.gz").write_bytes(gzip.compress(json.dumps(inst).encode()))
    assert c.keys_for(["ABC", "NOPE"]) == {"ABC": "NSE_EQ|INE1"}
    candles = {"status": "success", "data": {"candles": [
        ["2026-12-17T00:00:00+05:30", 100, 105, 99, 104, 120000, 0],
        ["2026-12-16T00:00:00+05:30", 98, 101, 97, 100, 90000, 0]]}}
    quotes = {"status": "success", "data": {"NSE_EQ:ABC": {"instrument_token": "NSE_EQ|INE1", "last_price": 104,
                                                           "net_change": 4, "volume": 120000, "average_price": 102.5,
                                                           "ohlc": {"open": 100, "high": 105, "low": 99}}}}
    seen = []

    def fake_get(url, params=None, timeout=None, headers=None):
        seen.append(url)
        assert headers["Authorization"] == "Bearer tok"
        return _Resp(candles if "historical-candle" in url else quotes)

    monkeypatch.setattr(c.session, "get", fake_get)
    df = c.daily_candles("NSE_EQ|INE1", pd.Timestamp("2026-12-01").date(), pd.Timestamp("2026-12-17").date())
    assert list(df["close"]) == [100, 104]          # sorted oldest first
    assert "NSE_EQ%7CINE1/days/1/2026-12-17/2026-12-01" in seen[-1]
    q = c.full_quotes(["NSE_EQ|INE1"])
    assert q["NSE_EQ|INE1"]["average_price"] == 102.5
    panel = build_panel_from_upstox(c, ["ABC"], days=10, end=pd.Timestamp("2026-12-17").date())
    assert list(panel["date"].dt.strftime("%Y-%m-%d")) == ["2026-12-16", "2026-12-17"]
    assert panel["deliv_pct"].isna().all()


def test_expired_token_message(tmp_path, monkeypatch):
    from smart_money.upstox import UpstoxClient, UpstoxError
    c = UpstoxClient("tok", tmp_path)
    monkeypatch.setattr(c.session, "get", lambda *a, **k: _Resp({"errors": []}, 401))
    with pytest.raises(UpstoxError, match="login"):
        c.get("/v2/user/profile")


def test_no_alerts_on_stale_previous_session_ticks(env):
    root, s, res, days = env
    from smart_money.live import LiveMonitor

    class Fake:
        token = "x"

        def keys_for(self, syms):
            return {x: f"NSE_EQ|{x}" for x in syms}

        def minute_candles(self, *a):
            raise RuntimeError("offline")

    (s.data_dir / "live_state.json").unlink(missing_ok=True)
    now = datetime(2026, 12, 21, 11, 0)          # e.g. a holiday morning
    m = LiveMonitor(s, Fake(), Alerter(s), clock=lambda: now)
    m.load()
    st = m.stocks["ACCUM"]
    trig, av = st.meta["trigger"], st.meta["avg_volume"]
    old = datetime(2026, 12, 18, 15, 29)          # last trade of the previous session
    ms = int((old - datetime(1970, 1, 1) - timedelta(hours=5, minutes=30)).total_seconds() * 1000)
    m.process([{"key": "NSE_EQ|ACCUM", "ltp": trig * 1.01, "cp": trig, "ltt": ms, "atp": trig, "vtt": av * 3}], "test")
    assert not st.alerted
