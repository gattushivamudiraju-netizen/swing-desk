"""Manual check of which free fundamentals sources answer from GitHub's servers (prints a short summary)."""
import json
import tempfile
import time
from pathlib import Path

from smart_money.nse import NSEClient, WEB
from smart_money.yahoo import YahooClient


def show(name, r):
    try:
        body = r.text[:600].replace("\n", " ")
    except Exception:  # noqa: BLE001
        body = ""
    print(f"== {name}: HTTP {r.status_code} {r.headers.get('content-type')} len={len(r.content)} :: {body}")


def main():
    c = NSEClient(Path(tempfile.mkdtemp()))
    c.warm_up()
    s = c.session
    paths = [
        "/api/corporates-financial-results?index=equities&symbol=MARICO&period=Quarterly",
        "/api/corporates-financial-results?index=equities&period=Quarterly&from_date=01-11-2026&to_date=20-12-2026",
        "/api/NextApi/apiClient/GetQuoteApi?functionName=getFinancialStatus&symbol=MARICO",
        "/api/NextApi/apiClient/GetQuoteApi?functionName=getIntegratedFilingData&symbol=MARICO",
    ]
    for path in paths:
        try:
            time.sleep(1.5)
            r = s.get(WEB + path, timeout=25, headers={"Referer": WEB + "/get-quotes/equity?symbol=MARICO"})
            show("NSE " + path, r)
            try:
                js = r.json()
                if isinstance(js, list):
                    print("   items", len(js), "toDates", sorted({x.get("toDate", "") for x in js}, key=lambda d: d[-4:] + d[3:6])[-6:])
                    print("   newest", json.dumps(max(js, key=lambda x: x.get("filingDate", "")[7:11] + x.get("filingDate", ""))[:1] if False else js[-1])[:800])
            except Exception as exc:  # noqa: BLE001
                print("   not json list", exc)
        except Exception as exc:  # noqa: BLE001
            print("== NSE", path, "failed", exc)


if __name__ == "__main__":
    main()
