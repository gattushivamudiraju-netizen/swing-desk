"""Settings and secrets.

Secrets (Upstox API key/secret/token, Telegram bot token) are read ONLY from a
local `.env` file or environment variables on your machine. They are never
written into code, reports or logs.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "general": {
        "data_dir": "data",
        "reports_dir": "reports",
        "capital": 500000,          # account capital in rupees, for position sizing
        "risk_per_trade_pct": 1.0,  # max risk per trade (prompt: 1%)
        "max_position_pct": 20.0,   # cap one position at this % of capital
        "min_reward_risk": 2.0,     # prompt: at least 1:2
    },
    "universe": {
        # nifty500 = NSE's Nifty 500 list (liquid, has industry tags)
        # all = every EQ-series stock in the bhavcopy that passes liquidity filters
        "mode": "nifty500",
        "min_price": 50.0,
        "min_avg_turnover_cr": 5.0,   # 20-day average traded value, Rs crore
        "allowed_series": ["EQ"],     # BE/BZ etc. are trade-to-trade (T2T): excluded
    },
    "scan": {
        "rvol_lookback": 20,
        "delivery_lookback": 10,
        "resistance_lookback": 50,
        "watch_min_score": 55,       # Watchlist B and live watching
        "plan_min_score": 70,        # trade plan (entry/SL/targets) only at or above this
        "extended_above_sma20_pct": 10.0,
        "spike_day_pct": 12.0,       # one-day move treated as speculative spike
        "max_stop_pct": 8.0,         # reject plans whose stop is wider than this
        "max_chase_atr_eod": 1.5,    # breakout close this many ATR above trigger = too late, wait
        "earnings_warning_days": 15, # warn if results are due inside the swing window
        "bulk_deal_days": 30,
        "insider_days": 90,
    },
    # Points per category. Two built-in schemes; pick with weights.scheme or
    # override any number under [weights.custom].
    "weights": {"scheme": "prompt1"},
    "regime": {
        "pause_alerts_in_risk_off": False,  # True = no breakout alerts when market is RISK-OFF
    },
    "live": {
        "breakout_buffer_pct": 0.2,
        "min_projected_rvol": 1.5,
        "max_chase_atr": 1.0,       # don't alert as an entry if price ran more than 1 ATR past trigger
        "near_trigger_pct": 1.0,    # heads-up when within this % of trigger
        "poll_seconds": 30,
        "max_symbols": 100,
        "radar": True,              # also scan the wider liquid universe live for sudden volume surges
        "radar_max": 400,
        "radar_min_pace": 3.0,      # volume pace vs normal for that time of day
        "radar_min_chg_pct": 2.0,
    },
    "backtest": {
        "max_hold_days": 20,
        "cost_pct_round_trip": 0.25,
        "entry": "next_open",
    },
    "alerts": {
        "channels": ["console"],    # add "telegram" once the bot is set up
    },
}

WEIGHT_SCHEMES: dict[str, dict[str, float]] = {
    # From your first prompt: Volume 20, Price action 20, Delivery 15,
    # Institutional 15 (12 disclosures + 3 F&O positioning), Relative strength 10,
    # Technical 10, Sector & fundamentals 10 (6 sector + 4 fundamentals).
    "prompt1": {
        "volume": 20, "price_action": 20, "delivery": 15, "institutional": 12,
        "derivatives": 3, "relative_strength": 10, "technical": 10,
        "sector": 6, "fundamentals": 4,
    },
    # From your second prompt: RVOL & volume-price 25, Delivery 25,
    # Technical 20, Sector & F&O 15, Catalyst / bulk deals 15.
    "prompt2": {
        "volume": 15, "price_action": 10, "delivery": 25, "institutional": 12,
        "derivatives": 7, "relative_strength": 0, "technical": 20,
        "sector": 8, "fundamentals": 3,
    },
}


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_env_file(path: Path) -> dict[str, str]:
    """Minimal .env reader (KEY=VALUE lines). Values never get printed."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


@dataclass
class Settings:
    raw: dict
    root: Path
    env: dict = field(default_factory=dict)

    def __getitem__(self, key):
        return self.raw[key]

    @property
    def data_dir(self) -> Path:
        p = self.root / self.raw["general"]["data_dir"]
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def reports_dir(self) -> Path:
        p = self.root / self.raw["general"]["reports_dir"]
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def weights(self) -> dict[str, float]:
        w = self.raw.get("weights", {})
        scheme = w.get("scheme", "prompt1")
        base = dict(WEIGHT_SCHEMES.get(scheme, WEIGHT_SCHEMES["prompt1"]))
        base.update({k: float(v) for k, v in w.get("custom", {}).items()})
        return base

    def secret(self, name: str, default: str | None = None) -> str | None:
        return os.environ.get(name) or self.env.get(name) or default


def load_settings(root: Path | None = None, config_name: str = "config.toml") -> Settings:
    root = Path(root) if root else ROOT
    raw = DEFAULTS
    cfg = root / config_name
    if cfg.exists():
        with cfg.open("rb") as fh:
            raw = _merge(DEFAULTS, tomllib.load(fh))
    env = load_env_file(root / ".env")
    return Settings(raw=raw, root=root, env=env)


def save_env_value(root: Path, key: str, value: str) -> None:
    """Write or replace one KEY=VALUE line in the local .env (used for the daily token)."""
    path = root / ".env"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out, done = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == key:
            out.append(f"{key}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{key}={value}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
