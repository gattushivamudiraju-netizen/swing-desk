"""Keep the site updating without relying on GitHub's cron, which can be late or skipped.

Runs as the last job of each "Scanner site" run. It waits until the next update is due, then
starts the next run with workflow_dispatch (allowed with the run's own token):
  * market hours (Mon-Fri 09:10-15:40 IST): about every 5 minutes
  * otherwise: at the next 09:12 or 19:10 IST on a weekday, checking in at least every ~5.5 hours
If another run of the workflow has started since this one (for example a cron run or a manual
run), this job stops without starting one, so only one chain keeps going.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
API = "https://api.github.com"
REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GH_TOKEN"]
RUN_ID = int(os.environ["GITHUB_RUN_ID"])
WORKFLOW = "site.yml"
MAX_WAIT = 5 * 3600 + 30 * 60        # stay under the 6-hour job limit
MARKET_GAP = 5 * 60                  # seconds between runs in market hours


def api(path: str, data: dict | None = None):
    req = urllib.request.Request(API + path, method="POST" if data is not None else "GET",
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return json.loads(body) if body else {}


def newer_run_exists(created: str) -> bool:
    runs = api(f"/repos/{REPO}/actions/workflows/{WORKFLOW}/runs?per_page=10").get("workflow_runs", [])
    return any(r["id"] != RUN_ID and r["created_at"] > created for r in runs)


def market_window(now: datetime) -> bool:
    return now.weekday() < 5 and (9, 10) <= (now.hour, now.minute) < (15, 40)


def next_due(now: datetime, started: datetime) -> datetime:
    if market_window(now):
        return started + timedelta(seconds=MARKET_GAP)
    d = now
    for _ in range(8):
        for hh, mm in ((9, 12), (19, 10)):
            t = d.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if t > now and t.weekday() < 5:
                return t
        d = (d + timedelta(days=1)).replace(hour=0, minute=0)
    return now + timedelta(hours=1)


def main() -> int:
    me = api(f"/repos/{REPO}/actions/runs/{RUN_ID}")
    created = me["created_at"]
    started = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone(IST)
    now = datetime.now(IST)
    due = min(next_due(now, started), now + timedelta(seconds=MAX_WAIT))
    print(f"Now {now:%a %H:%M} IST, next run at {due:%a %H:%M} IST", flush=True)
    while datetime.now(IST) < due:
        time.sleep(min(60, max(1, (due - datetime.now(IST)).total_seconds())))
        if newer_run_exists(created):
            print("A newer run has started; it keeps the updates going.")
            return 0
    if newer_run_exists(created):
        print("A newer run has started; it keeps the updates going.")
        return 0
    api(f"/repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches", {"ref": os.environ.get("GITHUB_REF_NAME", "main"),
                                                                    "inputs": {"mode": "auto"}})
    print("Started the next run.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
