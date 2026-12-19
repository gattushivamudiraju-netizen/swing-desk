# Smart Money Scanner (NSE swing trading)

Finds NSE stocks that show footprints of big-player buying, ranks them with a
100-point Smart Money Score, and alerts you live (through your Upstox API) when
one breaks out on strong volume. **It only sends alerts. It never places orders.**

> **Research tool, not investment advice.** Exchange data shows *what* traded,
> never *who* bought or *why*. A high score means the footprints look like
> accumulation; it can still fail. Always check the chart and the news, use the
> stop-loss, and risk only what you can afford to lose.

---

## What it does

**1. Evening scan (after NSE publishes data, ~7 PM IST)** - end-of-day data
- Scores every liquid Nifty 500 stock out of 100 and gives a verdict:
  STRONG ACCUMULATION / EARLY ACCUMULATION / NEUTRAL-WATCH / DISTRIBUTION / OPERATOR TRAP
- Three watchlists (from your first prompt):
  - **A - Institutional activity:** confirmed exchange disclosures (bulk/block deals by fund, insurer or FPI names, promoter market purchases, holding increases from your files)
  - **B - Potential accumulation:** score >= 55, still below resistance (inferred from price, volume, delivery)
  - **C - Breakouts today:** close above the 50-day high on 1.5x+ volume, strong close, reward:risk at least 1:2
- For every stock: price, sector, relative volume, delivery % vs average, VWAP, trend, RSI, relative strength vs Nifty and sector, F&O OI reading, confirmed vs inferred evidence, support/resistance, entry zone, stop, Target 1 and 2, reward:risk, position size for 1% risk, reasons it could fail, data quality.
- Trade plans are shown only when the score is **70 or more** (from your second prompt).
- Market regime (Nifty 50 vs its 50 DMA + breadth), sector rotation ranking, avoid list (traps and distribution).
- Report: `reports/<date>/report.html` (also `reports/latest.html`) and CSV files.

**2. Live monitor (9:15 AM - 3:30 PM)** - live Upstox prices
- Watches the evening watchlist on the Upstox market data feed (websocket, real-time ticks).
- **BREAKOUT** alert when price crosses the trigger, is above live VWAP, volume pace is >= 1.5x normal *for that time of day* (each stock's own intraday volume profile from Upstox 5-minute history), and it hasn't run more than 1 ATR past the trigger. Includes live entry zone, stop, targets, R:R and quantity.
- Also: NEAR trigger heads-up, EARLY (opening 15 minutes, unconfirmed), EXTENDED (don't chase), FAILED breakout, CLOSE_CONFIRM (holding into the close), STOP_HIT / T1_HIT for earlier alerts.
- **Radar:** also watches ~400 other liquid stocks and alerts on a sudden live volume surge (3x pace, +2%, above VWAP, near day high) that wasn't on the watchlist - marked unconfirmed until delivery data comes in the evening.
- Market regime is adjusted live from Nifty 50 (tone-down note, or pause alerts if you set `pause_alerts_in_risk_off = true`).
- Every alert shows the tick time and source: `LIVE Upstox feed` or `POLL Upstox REST quote` (fallback if the websocket goes quiet). Scores and delivery data are always labelled end-of-day.
- Live status page refreshes every 15 s: `reports/live_status.html`.

**3. Alert scorecard** - every alert is logged in `data/alerts_log.csv`; each evening the outcome is updated (T1, T2, STOP, EXPIRED, OPEN) so you can see real performance over time (`python -m smart_money track`).

**4. Backtest** - runs the same score and breakout rules on past data, split by score bucket and market regime, with false signals (stopped out) reported honestly.

---

## Phone website (Android, no computer)

The `webapp/` folder turns the scanner into a website that runs on your Android phone
in the free Termux app and opens in Chrome at `http://127.0.0.1:7860` (only your phone can see it).
It runs the same evening scan, the live Upstox feed and the alerts, and shows:
Breakouts, Near trigger (sorted by live distance to trigger), Institutional, Top scores,
a Trade board (each shortlisted stock moves by itself from Watching to Entered when price crosses the trigger, then to Target hit, Stop-loss hit or Expired; saved in data/board.json), a Money simulator (practice trades with virtual money, saved in the phone's browser), a Backtest tab (runs automatically once, and again from its button), Alerts and Market & data. Prices carry `LIVE` and the tick time; scores say end-of-day.

Prices start from free **Yahoo** quotes (may be delayed a few minutes, no VWAP). Add Upstox later for real-time prices with its **Analytics Token** (read-only, valid 1 year, no daily login):
account.upstox.com/developer/apps -> Analytics tab -> Generate Token.

Set-up on the phone:
1. Install **Termux** from F-Droid (f-droid.org/packages/com.termux).
2. Download `smart-money-phone.zip` to the phone's Downloads folder.
3. In Termux run `termux-setup-storage` and tap Allow.
4. Then run:
   `pkg install -y python && cd ~ && python -m zipfile -e ~/storage/downloads/smart-money-phone.zip . && bash ~/smart-money-scanner/termux/setup.sh`
   It installs the libraries and asks for your token (saved only in `~/smart-money-scanner/.env`).
5. Start it any time with `scanner`. Keep Termux open during market hours, and set
   Android Settings -> Apps -> Termux -> Battery to Unrestricted so it isn't stopped.

New token later: `bash ~/smart-money-scanner/termux/setup.sh token`.
The same app also runs on any Docker host (`python -m webapp.server`, port 7860; secrets as
environment variables `UPSTOX_ANALYTICS_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, optional `APP_PASSWORD`).

---

## Set-up (Windows, Mac or Linux)

You need Python 3.10 or newer.

```
cd smart-money-scanner
python -m venv .venv
.venv\Scripts\activate          (Mac/Linux: source .venv/bin/activate)
pip install -r requirements.txt
python -m smart_money init
```

`init` creates two files that stay on your computer:
- `config.toml` - your settings (capital, risk, thresholds). Set `capital` to your real trading capital.
- `.env` - your keys. **Never share this file or paste its contents into any chat.**

### Upstox API
1. Go to https://account.upstox.com/developer/apps and create an app.
2. Set the app's **Redirect URL** to `http://127.0.0.1:5055/callback`.
3. Open `.env` in a text editor and fill in `UPSTOX_API_KEY` and `UPSTOX_API_SECRET`.
4. Every trading morning (tokens expire ~3:30 AM): `python -m smart_money login`
   A browser opens, you log in to Upstox, and the token is saved to `.env` automatically.

### Telegram alerts on your phone (optional, recommended)
1. In Telegram, message **@BotFather**, send `/newbot`, follow the steps, copy the bot token.
2. Send any message to your new bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy the `chat` `id`.
3. Put both in `.env` (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`), and in `config.toml` set `channels = ["console", "telegram"]`.
4. Test: `python -m smart_money test-alert`

---

## Daily use

| When | Command |
|---|---|
| First time (downloads ~1 year of NSE data, takes 10-15 min, then cached) | `python -m smart_money fetch` |
| Every morning before 9:15 | `python -m smart_money login` |
| Market hours | `python -m smart_money live` |
| After 7 PM | `python -m smart_money evening` (fetch + scan + alert outcomes) |
| Or leave this running all week | `python -m smart_money run` |

`run` does it all on a schedule (weekdays): token check at 8:50 (sends you an alert if login is needed), live monitor 9:10-15:30, evening scan at 19:15.

Other commands: `check` (settings, token, last data fetch), `scan --date 2026-12-17`, `backtest --start 2024-01-01`, `track`, `live --poll` (REST quotes every 30 s instead of the websocket).

### Running the backtest on real data
```
python -m smart_money fetch --days 750
python -m smart_money backtest
```
Report: `reports/backtest_<start>_<end>/backtest.md`. Look at the table **By Smart Money Score**: if higher-score buckets don't show better average R than lower ones, the score isn't adding value in that period - adjust weights or thresholds before trusting it.

---

## The score (100 points)

Default weights follow your first prompt (`scheme = "prompt1"`):

| Category | Points | Built from |
|---|---|---|
| Volume & unusual activity | 20 | RVOL vs 20-day average, up-day vs down-day volume, pocket-pivot days |
| Price action & accumulation | 20 | higher highs/lows, strong closes, OBV rising / at high, A/D line rising |
| Delivery | 15 | delivery % surge vs 10-day average, delivery >= 50% on up days, delivery qty trend, higher delivery on up days |
| Institutional disclosures | 12 | bulk/block deal net buying (fund/insurer/FPI names count most; brokers, prop desks and same-day round trips removed), promoter market purchases, FII/DII/MF holding increase |
| F&O positioning | 3 | long build-up (price up + futures OI up), short covering |
| Relative strength | 10 | vs Nifty 50 (20 and 60 days), vs own sector |
| Technical structure | 10 | close > 20 EMA > 50 EMA, RSI 50-70, above day VWAP, tight base near resistance, above 200 DMA |
| Sector strength & rotation | 6 | sector above its 50-day average, sector rank |
| Fundamentals | 4 | sales and profit growth (from your file) |

`scheme = "prompt2"` uses your second prompt's weights (RVOL & volume-price 25, delivery 25, technical 20, sector & F&O 15, catalyst/deals 15). Any category can be overridden under `[weights.custom]`.

**Why prompt1 is the default:** it spreads the score over more independent kinds of evidence (relative strength and disclosures get their own points), while prompt2 puts 25 points on delivery %. Delivery % is structurally high for many large caps and low for heavily traded ones, so it is a noisy signal on its own. Run the backtest with both schemes and keep whichever does better on your data.

**Data integrity rules (from your prompts):**
- Missing or unverified data scores **0** and is shown as `DATA UNAVAILABLE`. Each stock also shows "max reachable with available data".
- Confirmed exchange disclosures are listed separately from inferred accumulation.
- FII/DII daily flows are shown as whole-market context only, never as stock-specific buying.
- Every figure carries its source and date; live figures carry the tick time.

**Red flags** (excluded or verdict downgraded): ASM/GSM surveillance, trade-to-trade series (BE/BZ), narrow 2%/5% circuit band, upper circuit hit, promoter pledge >= 25%, spike without delivery (operator trap), churn at resistance, distribution footprint, F&O short build-up / long unwinding, more than 10% above 20 DMA (extended), results due within 15 days (warning), your own flags.

**Trade plan rules:** trigger = 50-day high + 0.2%; stop = higher of 10-day low and entry - 2 ATR (rejected if wider than 8%); Target 1 = 52-week high if above entry, else 2R; Target 2 = larger of 3R and measured move; quantity = 1% of capital / (entry - stop), capped at 20% of capital; plans below 1:2 are rejected.

---

## Data sources and what works

| Data | Source | Freshness |
|---|---|---|
| Live price, volume, VWAP, day high/low | Upstox Market Data Feed V3 (websocket) | real-time |
| Fallback live quotes | Upstox REST market quotes | every 30 s |
| Intraday volume profile | Upstox historical 5-minute candles | last ~20 days |
| Daily OHLC, VWAP, **delivery qty/%** | NSE `sec_bhavdata_full` archive | end-of-day, ~6-7 PM |
| Nifty 50 / index closes | NSE `ind_close_all` archive | end-of-day |
| Futures open interest | NSE F&O UDiFF bhavcopy | end-of-day |
| Bulk / block deals | NSE `bulk.csv`, `block.csv` (+ history API when allowed) | end-of-day; history builds up from the day you start |
| Nifty 500 list + industry, price bands | NSE archive lists | weekly / daily |
| Insider (PIT), ASM/GSM, results calendar, pledge, FII/DII | NSE website APIs | best effort |

NSE's website APIs often block scripts. The archive files usually work; when something is blocked the run carries on and that evidence shows `DATA UNAVAILABLE`. If NSE blocks the archives too, `python -m smart_money scan --source upstox` builds price history from Upstox daily candles (no delivery data in that mode).

**Your own files (optional)** in `data/manual/` (CSV, first row = column names):
- `shareholding.csv`: `symbol,quarter,fii_pct,dii_pct` (two or more quarters per stock)
- `mf_holdings.csv`: `symbol,month,mf_pct` (from monthly mutual fund portfolio disclosures)
- `fundamentals.csv`: `symbol,sales_growth_yoy,profit_growth_yoy`
- `pledge.csv`: `symbol,pledge_pct`
- `events.csv`: `symbol,date,purpose` (results dates)
- `flags.csv`: `symbol,flag` (e.g. governance concern - excludes the stock)

Market cap, mutual fund portfolios and shareholding have no reliable free machine-readable feed, so they come from these files or show `DATA UNAVAILABLE`.

---

## SEBI rules for retail API use

This app **only reads market data and sends you alerts; you place every order yourself** in Upstox or Groww. SEBI's retail algo framework (circular of 4 Feb 2025, fully in force for all brokers from 1 April 2026) applies to orders placed automatically through broker APIs: orders must come from a static IP registered with your broker, strategies above the exchange's order-rate threshold must be registered, and brokers are responsible for the algos they offer. If you ever add automatic order placing, check those rules and Upstox's API terms first.

Your Upstox API key, secret and daily token stay in `.env` on your computer. They are never written to reports or logs.

---

## Files

```
smart_money/
  nse.py        NSE downloads and parsers (polite: ~1 request/second, everything cached)
  upstox.py     Upstox login, instruments, candles, quotes
  feed.py       Upstox live feed client (websocket + protobuf; keeps TLS certificate checks on)
  features.py   indicators (all backward-looking, so the backtest has no look-ahead)
  scoring.py    100-point score, red flags, verdicts
  levels.py     entry, stop, targets, reward:risk, position size
  scanner.py    evening scan and watchlists
  report.py     Markdown / HTML / CSV reports
  live.py       live monitor, radar and alerts
  alerts.py     console, Telegram, alert log
  tracker.py    alert outcomes
  backtest.py   walk-forward backtest
tests/          offline tests with synthetic NSE-format data: python -m pytest -q
```

Why not the official `upstox-python-sdk`? It depends on an old `uuid` package that fails to install on newer Python versions, and its websocket turns off certificate checks. `feed.py` speaks the same protocol directly.
