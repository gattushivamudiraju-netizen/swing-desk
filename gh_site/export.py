"""Print a compact copy of the cached price history in the log (gzip + base64), for research offline."""
from __future__ import annotations

import base64
import gzip
import pickle
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from smart_money.config import load_settings
from smart_money.nse import load_cached_deals
from smart_money.data import load_fo_panel, load_index_panel, load_price_panel, load_universe


def main() -> None:
    s = load_settings(Path.cwd())
    panel = load_price_panel(s)
    panel = panel[panel["series"] == "EQ"]
    uni = load_universe(s)
    top = panel.groupby("symbol")["turnover_lacs"].mean().sort_values(ascending=False)
    keep = set(top.index[:700])
    if uni is not None:
        keep |= set(uni["symbol"])
    panel = panel[panel["symbol"].isin(keep)].copy()
    for c in panel.columns:
        if panel[c].dtype == "float64":
            panel[c] = panel[c].astype("float32")
    panel["symbol"] = panel["symbol"].astype("category")
    panel["series"] = panel["series"].astype("category")
    idx = load_index_panel(s)
    if not idx.empty:
        idx = idx[idx["index"].str.lower().isin(["nifty 50", "nifty 500", "nifty midcap 150", "nifty smallcap 250"])]
    try:
        fo = load_fo_panel(s)
    except Exception:  # noqa: BLE001
        fo = None
    try:
        deals = load_cached_deals(s.data_dir / "nse")
    except Exception:  # noqa: BLE001
        deals = None
    blob = gzip.compress(pickle.dumps({"panel": panel, "index": idx, "universe": uni, "fo": fo, "deals": deals},
                                      protocol=4), 9)
    b64 = base64.b64encode(blob).decode()
    print(f"== export rows={len(panel)} symbols={panel['symbol'].nunique()} bytes={len(blob)}")
    for i in range(0, len(b64), 4000):
        print(b64[i:i + 4000])
    print("== end export")


if __name__ == "__main__":
    main()
