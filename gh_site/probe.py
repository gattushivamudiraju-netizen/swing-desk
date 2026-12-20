"""Manual check of which free fundamentals sources answer from GitHub's servers (prints a short summary)."""
import json
import tempfile
import time
from pathlib import Path

from smart_money.nse import NSEClient, WEB
from smart_money.yahoo import YahooClient


def show(name, r):
    try:
        body = r.text[:1500].replace("\n", " ")
    except Exception:  # noqa: BLE001
        body = ""
    print(f"== {name}: HTTP {r.status_code} {r.headers.get('content-type')} len={len(r.content)} :: {body}")


def main():
    c = NSEClient(Path(tempfile.mkdtemp()))
    c.warm_up()
    s = c.session
    paths = [
        "/api/quote-equity?symbol=MARICO",
        "/api/quote-equity?symbol=MARICO&section=trade_info",
        "/api/results-comparision?symbol=MARICO",
        "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData&marketType=N&series=EQ&symbol=MARICO",
        "/api/NextApi/apiClient/GetQuoteApi?functionName=getFinancialResultData&symbol=MARICO",
        "/api/corporates-financial-results?index=equities&symbol=MARICO&period=Quarterly",
        "/api/corp-info?symbol=MARICO&corpType=shareholdings&market=equities",
    ]
    for path in paths:
        try:
            time.sleep(1.5)
            r = s.get(WEB + path, timeout=25, headers={"Referer": WEB + "/get-quotes/equity?symbol=MARICO"})
            show("NSE " + path, r)
        except Exception as exc:  # noqa: BLE001
            print("== NSE", path, "failed", exc)
    y = YahooClient()
    for host in ("query1", "query2"):
        try:
            time.sleep(2)
            r = y.s.get(f"https://{host}.finance.yahoo.com/v7/finance/quote", params={"symbols": "MARICO.NS"}, timeout=20)
            show(f"Yahoo {host} quote", r)
        except Exception as exc:  # noqa: BLE001
            print("== Yahoo failed", exc)


if __name__ == "__main__":
    main()
