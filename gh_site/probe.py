"""Manual check of which free intraday price sources answer from GitHub's servers (prints a short summary)."""
import json
import tempfile
import time
from pathlib import Path

import requests

from smart_money.nse import NSEClient, WEB
from smart_money.yahoo import YahooClient


def show(name, r):
    try:
        body = r.text[:300].replace("\n", " ")
    except Exception:  # noqa: BLE001
        body = ""
    print(f"== {name}: HTTP {r.status_code} {r.headers.get('content-type')} len={len(r.content)} :: {body}")


def main():
    c = NSEClient(Path(tempfile.mkdtemp()))
    c.warm_up()
    s = c.session
    for path in ("/api/chart-databyindex?index=MARICOEQN",
                 "/api/chart-databyindex?index=MARICOEQN&preopen=false",
                 "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolChartData&symbol=MARICOEQN&days=1D",
                 "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolChartData&symbol=MARICOEQN&days=5D",
                 "/api/chart-databyindex?index=NIFTY%2050&indices=true"):
        try:
            time.sleep(1.2)
            show("NSE " + path, s.get(WEB + path, timeout=20, headers={"Referer": WEB + "/get-quotes/equity?symbol=MARICO"}))
        except Exception as exc:  # noqa: BLE001
            print("== NSE", path, "failed", exc)
    y = YahooClient()
    for sym in ("MARICO.NS", "TCS.NS", "^NSEI"):
        for host in ("query1", "query2"):
            try:
                time.sleep(1.5)
                r = y.session.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}",
                                  params={"interval": "15m", "range": "5d"}, timeout=20)
                show(f"Yahoo {host} {sym} 15m", r)
            except Exception as exc:  # noqa: BLE001
                print("== Yahoo", sym, "failed", exc)


if __name__ == "__main__":
    main()
