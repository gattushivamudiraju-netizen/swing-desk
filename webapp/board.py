"""Trade board: every shortlisted stock moves through bins on its own as prices arrive.

Since rules v2 (Dec 2026) the shortlist is the evening's pullback buys: each one is watched
for the next session only, enters when the price crosses its trigger (not if it is already
above the no-chase price), gets stop = entry - 2 ATR and one target at 3x the risk.

  WATCHING  shortlisted by the evening scan, waiting for the price to cross its entry trigger
  ENTERED   price crossed the trigger -> entry recorded at that price, with the plan's stop and targets
  TARGET    Target 1 reached (stop moves to entry for the rest; Target 2 closes it)
  STOPPED   stop-loss reached before Target 1
  EXPIRED   neither within max_hold_days trading days (closed at the last price)

This tracks the scanner's own signals as paper trades so you can see how they do.
It never places orders. Entries and exits use the price the site saw (live feed,
REST quote or Yahoo), which can differ from what a real order would get.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import numpy as np

CLOSED = {"STOPPED", "T2", "STOP_AFTER_T1", "EXPIRED"}


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"items": {}, "closed": [], "updated": None}


def save(path: Path, board: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(board, default=str), encoding="utf-8")
    tmp.replace(path)


def levels_of(s: dict) -> dict | None:
    lv = s.get("levels") or {}
    trig = s.get("trigger_live") or lv.get("trigger")
    stop, t1, t2 = lv.get("stop"), lv.get("t1"), lv.get("t2")
    if not trig or not stop or not t1 or stop >= trig:
        return None
    if t1 <= trig:
        risk = trig - stop
        t1, t2 = trig + 2 * risk, trig + 3 * risk
    return {"trigger": round(trig, 2), "stop": round(stop, 2), "t1": round(t1, 2),
            "t2": round(max(t2 or 0, t1 + (t1 - trig) / 2), 2)}


def sync(board: dict, snap: dict, today: date) -> dict:
    """Bring the WATCHING bin in line with the latest evening shortlist."""
    items = board.setdefault("items", {})
    short = {}
    for s in snap.get("stocks", []):
        pb = s.get("pb")
        if not pb:
            continue
        short[s["symbol"]] = (s, {"trigger": pb["trigger"], "stop": pb["stop"], "t1": pb["t1"], "t2": pb["t1"],
                                  "chase_max": pb.get("chase_max"), "rules": "v2"})
    for sym in [k for k, v in items.items() if v["status"] == "WATCHING" and k not in short]:
        del items[sym]                       # dropped from the shortlist before it ever triggered
    for sym, (s, lv) in short.items():
        it = items.get(sym)
        if it and it["status"] != "WATCHING":
            continue                         # already entered: keep its entry levels
        base = it or {"symbol": sym, "status": "WATCHING", "added": str(today)}
        base.update({**lv, "score": s.get("score"), "verdict": s.get("verdict"), "lists": s.get("lists"),
                     "plan_ok": bool(s.get("plan")), "atr": s.get("atr"), "eod_date": snap.get("eod_date"),
                     "company": s.get("company"), "patterns": [x["name"] for x in (s.get("patterns") or [])]})
        items[sym] = base
    return board


def update(board: dict, prices: dict, now: datetime, max_hold: int = 20, max_chase_atr: float = 1.0) -> list[str]:
    """Move items between bins from {symbol: {ltp, time}}. Only today's in-session prices count."""
    moved = []
    today = now.date()
    items = board.setdefault("items", {})
    for sym, it in list(items.items()):
        q = prices.get(sym) or {}
        px, t = q.get("ltp"), q.get("time")
        if px is None or not t or str(t)[:10] != str(today):
            continue
        it["last"], it["last_time"] = px, t
        st = it["status"]
        if st == "WATCHING":
            if px >= it["trigger"]:
                if it.get("chase_max") and px > it["chase_max"]:
                    if not it.get("too_high"):
                        it["too_high"] = True
                        moved.append(f"{sym} is already above its no-chase price {it['chase_max']:.2f}, not entering")
                    continue
                upd = {"status": "ENTERED", "entry": px, "entry_time": t,
                       "late": bool(it.get("atr") and px > it["trigger"] + max_chase_atr * it["atr"])}
                if it.get("rules") == "v2" and it.get("atr"):
                    stop = round(px - 2 * it["atr"], 2)
                    upd.update({"stop": stop, "t1": round(px + 3 * (px - stop), 2), "t2": round(px + 3 * (px - stop), 2),
                                "late": False})
                upd["risk"] = round(px - upd.get("stop", it["stop"]), 2)
                it.update(upd)
                moved.append(f"{sym} entered at {px:.2f} (stop {it['stop']:.2f}, target {it['t1']:.2f})")
            continue
        if st in ("ENTERED", "TARGET"):
            it["high_since"] = max(it.get("high_since") or px, px)
            stop_now = it["entry"] if st == "TARGET" else it["stop"]
            if px <= stop_now:
                _close(board, sym, it, px, t, "STOP_AFTER_T1" if st == "TARGET" else "STOPPED")
                moved.append(f"{sym} stop-loss hit at {px:.2f}")
            elif px >= it["t2"]:
                _close(board, sym, it, px, t, "T2")
                moved.append(f"{sym} reached its target at {px:.2f}" if it.get("rules") == "v2" else f"{sym} reached Target 2 at {px:.2f}")
            elif st == "ENTERED" and px >= it["t1"]:
                it.update({"status": "TARGET", "t1_time": t, "t1_price": px})
                moved.append(f"{sym} reached Target 1 at {px:.2f}")
            else:
                try:
                    held = int(np.busday_count(str(it["entry_time"])[:10], str(today))) + 1
                except ValueError:
                    held = 0
                if held > max_hold:
                    _close(board, sym, it, px, t, "EXPIRED")
                    moved.append(f"{sym} expired after {max_hold} days at {px:.2f}")
    board["updated"] = now.isoformat(timespec="seconds")
    return moved


def _close(board: dict, sym: str, it: dict, px: float, t: str, why: str) -> None:
    risk = it.get("risk") or (it["entry"] - it["stop"])
    if why == "STOP_AFTER_T1":
        # half booked at Target 1, the rest out at entry
        r = 0.5 * ((it.get("t1_price") or it["t1"]) - it["entry"]) / risk + 0.5 * (px - it["entry"]) / risk
    elif why == "T2" and it.get("t1_price"):
        r = 0.5 * (it["t1_price"] - it["entry"]) / risk + 0.5 * (px - it["entry"]) / risk
    else:
        r = (px - it["entry"]) / risk if risk else 0
    rec = {**it, "status": why, "exit": px, "exit_time": t, "r": round(r, 2),
           "ret_pct": round((px / it["entry"] - 1) * 100, 2)}
    board.setdefault("closed", []).insert(0, rec)
    board["closed"] = board["closed"][:300]
    del board["items"][sym]


def summary(board: dict) -> dict:
    items = board.get("items", {}).values()
    closed = board.get("closed", [])
    rs = [c["r"] for c in closed if c.get("r") is not None]
    wins = [r for r in rs if r > 0]
    return {"watching": sum(i["status"] == "WATCHING" for i in items),
            "entered": sum(i["status"] == "ENTERED" for i in items),
            "target_open": sum(i["status"] == "TARGET" for i in items),
            "closed": len(closed), "win_rate_pct": round(len(wins) / len(rs) * 100, 1) if rs else None,
            "avg_r": round(sum(rs) / len(rs), 2) if rs else None, "total_r": round(sum(rs), 2) if rs else None}
