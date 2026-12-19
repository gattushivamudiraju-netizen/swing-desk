"""Alert channels: console (always), alert log file (always), Telegram (optional).

Telegram set-up: create a bot with @BotFather, put TELEGRAM_BOT_TOKEN and
TELEGRAM_CHAT_ID in your local .env, add "telegram" to [alerts] channels.
"""
from __future__ import annotations

import csv
import logging
import threading
from datetime import datetime
from pathlib import Path

import requests

log = logging.getLogger(__name__)

LOG_FIELDS = ["alert_id", "time_ist", "date", "symbol", "type", "ltp", "vwap", "proj_rvol", "trigger", "entry",
              "stop", "t1", "t2", "rr", "qty", "score", "verdict", "plan_allowed", "regime", "data_source",
              "message", "outcome", "outcome_date", "outcome_price", "r_multiple", "max_up_pct", "max_down_pct",
              "days_open"]


class Alerter:
    def __init__(self, settings, log_path: Path | None = None):
        self.settings = settings
        self.channels = [c.lower() for c in settings["alerts"]["channels"]]
        self.log_path = log_path or (settings.data_dir / "alerts_log.csv")
        self._lock = threading.Lock()
        self.tg_token = settings.secret("TELEGRAM_BOT_TOKEN")
        self.tg_chat = settings.secret("TELEGRAM_CHAT_ID")
        if "telegram" in self.channels and not (self.tg_token and self.tg_chat):
            log.warning("Telegram is enabled but TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are missing in .env")

    def send(self, text: str, record: dict | None = None) -> None:
        with self._lock:
            print("\n" + "=" * 70 + "\n" + text + "\n" + "=" * 70, flush=True)
            if record is not None:
                self._append(record | {"message": text.replace("\n", " | ")})
            if "telegram" in self.channels and self.tg_token and self.tg_chat:
                self._telegram(text)

    def _append(self, record: dict) -> None:
        new = not self.log_path.exists()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=LOG_FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow({k: record.get(k, "") for k in LOG_FIELDS})

    def _telegram(self, text: str) -> None:
        try:
            r = requests.post(f"https://api.telegram.org/bot{self.tg_token}/sendMessage",
                              data={"chat_id": self.tg_chat, "text": text[:4000],
                                    "disable_web_page_preview": "true"}, timeout=10)
            if r.status_code != 200:
                log.warning("Telegram send failed: HTTP %s", r.status_code)
        except requests.RequestException as exc:
            log.warning("Telegram send failed: %s", exc)


def new_alert_id(symbol: str, kind: str, when: datetime) -> str:
    return f"{when:%Y%m%d}-{symbol}-{kind}"
