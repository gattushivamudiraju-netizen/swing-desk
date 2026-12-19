"""Command line: python -m smart_money <command>

  init         create config.toml and .env from the examples
  login        get today's Upstox access token (once each morning)
  check        check settings, token and data sources
  fetch        download / update NSE end-of-day data
  scan         run the evening scan and write watchlists + report
  evening      fetch + scan + update alert outcomes (run after ~7 PM IST)
  live         live breakout monitor on the Upstox feed (market hours)
  backtest     test the rules on past data
  track        update alert outcomes and print the alert scorecard
  test-alert   send a test alert to your channels
  run          all of the above on a schedule, every weekday
"""
from __future__ import annotations

import argparse
import http.server
import logging
import shutil
import sys
import threading
import time
import urllib.parse
import webbrowser

from .config import ROOT, load_settings, save_env_value
from .nse import now_ist

log = logging.getLogger("smart_money")


def _settings(args):
    return load_settings(args.root)


def cmd_init(args):
    root = args.root or ROOT
    for src, dst in (("config.example.toml", "config.toml"), (".env.example", ".env")):
        s, d = root / src, root / dst
        if d.exists():
            print(f"{dst} already exists - left as is")
        elif s.exists():
            shutil.copy(s, d)
            print(f"Created {dst} - open it and fill in your values")
    (root / "data" / "manual").mkdir(parents=True, exist_ok=True)


def cmd_login(args):
    from .upstox import UpstoxClient, UpstoxError
    s = _settings(args)
    key, secret = s.secret("UPSTOX_API_KEY"), s.secret("UPSTOX_API_SECRET")
    redirect = s.secret("UPSTOX_REDIRECT_URI", "http://127.0.0.1:5055/callback")
    if not key or not secret:
        sys.exit("Put UPSTOX_API_KEY, UPSTOX_API_SECRET and UPSTOX_REDIRECT_URI in your .env first (see README).")
    url = UpstoxClient.login_url(key, redirect)
    code = None
    parsed = urllib.parse.urlparse(redirect)
    if parsed.hostname in ("127.0.0.1", "localhost") and parsed.port:
        code = _capture_code(parsed, url)
    if not code:
        print("\nOpen this link, log in to Upstox, then copy the full address of the page you land on:\n")
        print(url + "\n")
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
        back = input("Paste the address here: ").strip()
        code = urllib.parse.parse_qs(urllib.parse.urlparse(back).query).get("code", [back])[0]
    try:
        token = UpstoxClient.exchange_code(key, secret, redirect, code)
    except UpstoxError as exc:
        sys.exit(str(exc))
    save_env_value(s.root, "UPSTOX_ACCESS_TOKEN", token)
    print("Token saved to your local .env (valid until about 3:30 AM tomorrow).")


def _capture_code(parsed, url, timeout=180):
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in q:
                got["code"] = q["code"][0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h3>Logged in. You can close this tab and go back to the terminal.</h3>")

        def log_message(self, *a):
            pass

    try:
        srv = http.server.HTTPServer((parsed.hostname, parsed.port), H)
    except OSError:
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("\nOpening the Upstox login page in your browser. If it doesn't open, use this link:\n" + url + "\n")
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass
    t0 = time.time()
    while "code" not in got and time.time() - t0 < timeout:
        time.sleep(0.5)
    srv.shutdown()
    return got.get("code")


def _client(s):
    from .upstox import UpstoxClient
    return UpstoxClient(s.secret("UPSTOX_ACCESS_TOKEN"), s.data_dir / "upstox")


def cmd_check(args):
    s = _settings(args)
    print(f"Folder: {s.root}")
    print(f"Weights scheme: {s['weights'].get('scheme')} -> {s.weights}")
    print(f"Alert channels: {s['alerts']['channels']}")
    tok = s.secret("UPSTOX_ACCESS_TOKEN")
    if tok:
        ok = _client(s).check_token()
        print(f"Upstox token: {'valid' if ok else 'NOT valid - run login'}")
    else:
        print("Upstox token: missing - run: python -m smart_money login")
    st = s.data_dir / "fetch_status.json"
    print(f"Last fetch: {st.read_text() if st.exists() else 'never - run: python -m smart_money fetch'}")


def cmd_fetch(args):
    from .data import fetch
    s = _settings(args)
    print("Downloading NSE end-of-day data (cached; first run takes a few minutes)...")
    st = fetch(s, days=args.days, with_fo=not args.no_fo, fo_days=args.fo_days)
    for k, v in st.items():
        print(f"  {k}: {v}")
    if not st.get("bhavcopy_days"):
        print("\nNSE archives did not respond. If NSE keeps blocking, use: python -m smart_money scan --source upstox")


def cmd_scan(args):
    from .scanner import run_scan
    s = _settings(args)
    if args.source == "upstox":
        _upstox_fallback_panel(s, args)
    res = run_scan(s, args.date)
    print(f"\nScan for {res['as_of']:%d-%b-%Y} ({res['seconds']:.1f} s) | regime {res['regime_label']}")
    for k in "ABC":
        print(f"Watchlist {k}: {', '.join(res[k]['symbol'].head(15)) or 'none'}")
    print(f"\nReport: {res['paths']['html']}")


def _upstox_fallback_panel(s, args):
    """Build a bhavcopy-like cache from Upstox daily candles when NSE blocks downloads (no delivery data)."""
    from .data import load_universe
    from .upstox import build_panel_from_upstox
    uni = load_universe(s)
    if uni is None:
        sys.exit("Need the Nifty 500 list at least once (python -m smart_money fetch) for the Upstox fallback.")
    panel = build_panel_from_upstox(_client(s), uni["symbol"].tolist(), days=320)
    if panel.empty:
        sys.exit("Upstox returned no candles - check your token.")
    folder = s.data_dir / "nse" / "bhav"
    folder.mkdir(parents=True, exist_ok=True)
    for d, part in panel.groupby("date"):
        p = folder / f"sec_bhavdata_full_{d:%d%m%Y}.csv"
        if p.exists() and p.stat().st_size > 100:
            continue
        out = part.assign(DATE1=d.strftime("%d-%b-%Y"))
        out = out.rename(columns={"symbol": "SYMBOL", "series": "SERIES", "prev_close": "PREV_CLOSE",
                                  "open": "OPEN_PRICE", "high": "HIGH_PRICE", "low": "LOW_PRICE",
                                  "close": "CLOSE_PRICE", "vwap": "AVG_PRICE", "volume": "TTL_TRD_QNTY",
                                  "turnover_lacs": "TURNOVER_LACS", "deliv_qty": "DELIV_QTY", "deliv_pct": "DELIV_PER"})
        out["LAST_PRICE"] = out["CLOSE_PRICE"]
        out["NO_OF_TRADES"] = ""
        out.to_csv(p, index=False)
    print("Built price history from Upstox candles (delivery % will show DATA UNAVAILABLE).")


def cmd_evening(args):
    from .tracker import summary, update_outcomes
    cmd_fetch(args)
    cmd_scan(args)
    s = _settings(args)
    print("\n" + summary(update_outcomes(s)))


def cmd_live(args):
    from .live import LiveMonitor
    s = _settings(args)
    c = _client(s)
    if not c.token or not c.check_token():
        sys.exit("Upstox token missing or expired. Run: python -m smart_money login")
    m = LiveMonitor(s, c)
    m.load(use_own_curves=not args.fast)
    print(f"Watching {len(m.stocks)} stocks. Live status page: {m.status_path}")
    if args.poll:
        m.run_poll()
    else:
        m.run_stream()


def cmd_backtest(args):
    from .backtest import run_backtest
    s = _settings(args)
    res = run_backtest(s, args.start, args.end)
    print(open(res["paths"]["md"], encoding="utf-8").read())


def cmd_track(args):
    from .tracker import summary, update_outcomes
    s = _settings(args)
    print(summary(update_outcomes(s)))


def cmd_test_alert(args):
    from .alerts import Alerter
    s = _settings(args)
    Alerter(s).send(f"Test alert from Smart Money Scanner at {now_ist():%d-%b %H:%M:%S} IST. Alerts are working.")


def cmd_run(args):
    """Weekday schedule: 08:50 token check, 09:10-15:30 live, 19:15 evening scan."""
    from .alerts import Alerter
    s = _settings(args)
    al = Alerter(s)
    done: dict[str, str] = {}
    print("Scheduler running. Ctrl+C to stop.")
    while True:
        now = now_ist()
        today = str(now.date())
        if now.weekday() < 5:
            hm = now.hour * 60 + now.minute
            if 8 * 60 + 50 <= hm < 9 * 60 + 10 and done.get("token") != today:
                s = _settings(args)
                ok = bool(s.secret("UPSTOX_ACCESS_TOKEN")) and _client(s).check_token()
                if not ok:
                    al.send("Upstox login needed for today's live alerts: run  python -m smart_money login")
                done["token"] = today
            if 9 * 60 + 10 <= hm < 15 * 60 + 30 and done.get("live") != today:
                done["live"] = today
                try:
                    cmd_live(argparse.Namespace(**{**vars(args), "poll": False, "fast": False}))
                except SystemExit as exc:
                    log.error("Live monitor did not start: %s", exc)
                except Exception as exc:  # noqa: BLE001
                    log.exception("Live monitor crashed: %s", exc)
                    al.send(f"Live monitor stopped with an error: {exc}")
            if hm >= 19 * 60 + 15 and done.get("evening") != today:
                done["evening"] = today
                try:
                    cmd_evening(argparse.Namespace(**{**vars(args), "days": 300, "no_fo": False, "fo_days": 30,
                                                      "date": None, "source": "nse"}))
                except Exception as exc:  # noqa: BLE001
                    log.exception("Evening scan failed: %s", exc)
                    al.send(f"Evening scan failed: {exc}")
        time.sleep(30)


def main(argv=None):
    p = argparse.ArgumentParser(prog="smart_money", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=lambda x: __import__("pathlib").Path(x).resolve(), default=None,
                   help="project folder (default: this folder)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("login")
    sub.add_parser("check")
    f = sub.add_parser("fetch")
    f.add_argument("--days", type=int, default=300)
    f.add_argument("--fo-days", type=int, default=30)
    f.add_argument("--no-fo", action="store_true")
    sc = sub.add_parser("scan")
    sc.add_argument("--date", help="YYYY-MM-DD (default: latest day in cache)")
    sc.add_argument("--source", choices=["nse", "upstox"], default="nse")
    ev = sub.add_parser("evening")
    ev.add_argument("--days", type=int, default=300)
    ev.add_argument("--fo-days", type=int, default=30)
    ev.add_argument("--no-fo", action="store_true")
    ev.add_argument("--date")
    ev.add_argument("--source", choices=["nse", "upstox"], default="nse")
    lv = sub.add_parser("live")
    lv.add_argument("--poll", action="store_true", help="use REST quotes every 30 s instead of the websocket")
    lv.add_argument("--fast", action="store_true", help="skip loading each stock's intraday volume profile")
    bt = sub.add_parser("backtest")
    bt.add_argument("--start")
    bt.add_argument("--end")
    sub.add_parser("track")
    sub.add_parser("test-alert")
    sub.add_parser("run")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    {"init": cmd_init, "login": cmd_login, "check": cmd_check, "fetch": cmd_fetch, "scan": cmd_scan,
     "evening": cmd_evening, "live": cmd_live, "backtest": cmd_backtest, "track": cmd_track,
     "test-alert": cmd_test_alert, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    main()
