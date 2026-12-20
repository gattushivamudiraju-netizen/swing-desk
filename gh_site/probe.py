"""Manual check of which free fundamentals sources answer from GitHub's servers (prints a short summary)."""
import json
import tempfile
import time
from pathlib import Path

from smart_money.nse import NSEClient, WEB
from smart_money.yahoo import YahooClient


def show(name, r):
    try:
        body = r.text[:20000].replace("\n", " ")
    except Exception:  # noqa: BLE001
        body = ""
    print(f"== {name}: HTTP {r.status_code} {r.headers.get('content-type')} len={len(r.content)} :: {body}")


def main():
    c = NSEClient(Path(tempfile.mkdtemp()))
    c.warm_up()
    s = c.session
    paths = [
        "/api/results-comparision?symbol=MARICO",
        "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData&marketType=N&series=EQ&symbol=MARICO",
        "/api/results-comparision?symbol=WIPRO",
        "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData&marketType=N&series=EQ&symbol=WIPRO",
        "/api/NextApi/apiClient/GetQuoteApi?functionName=getShareholdingPattern&symbol=MARICO",
        "/api/NextApi/apiClient/GetQuoteApi?functionName=getCorpShareHoldingData&symbol=MARICO",
    ]
    for path in paths:
        try:
            time.sleep(1.5)
            r = s.get(WEB + path, timeout=25, headers={"Referer": WEB + "/get-quotes/equity?symbol=MARICO"})
            show("NSE " + path, r)
        except Exception as exc:  # noqa: BLE001
            print("== NSE", path, "failed", exc)


if __name__ == "__main__":
    main()
