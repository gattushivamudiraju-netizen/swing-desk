# Smart Money Swing Desk

**Live website:** https://gattushivamudiraju-netizen.github.io/swing-desk/

A phone-friendly website for an NSE swing-trading scanner. It looks for footprints of
institutional buying (volume, delivery %, price action, bulk/block deals, F&O open interest,
relative strength), scores stocks out of 100, and tracks the shortlist on a trade board:
Watching -> Entered (price crossed the entry trigger) -> Target hit / Stop-loss hit / Expired.
It also has a money simulator (practice trades with virtual money, saved in your browser)
and a backtest of the same rules on past data.

> **Research tool, not investment advice.** Exchange data shows what traded, never who bought
> or why. A high score can still fail. This site only shows alerts and paper tracking; it never
> places orders.

## Trading rules v2: pullback buys (December 2026)

The first rules bought breakouts (close above the 50-day high on strong volume). On real NSE
data from February to December 2026 they lost about 0.2R per trade, so the trade board now
follows pullback rules instead (`smart_money/pullback.py`):

* **Setup after the close:** a 50-day breakout in the last 20 sessions, price above a rising
  50-day average, stronger than the Nifty over 60 sessions, today's low within 1% of the
  20-day EMA, and the market RISK-ON.
* **Next session:** buy only above the setup day's high + 0.2%, not if it opens more than
  0.5 ATR above that. Stop = entry - 2 ATR; one target at 3x the risk; out after 20 sessions.

The rules were picked using February to August 2026 only; September to December was kept
aside as a test. Average per finished trade (0.25% costs included):

| Period | New pullback rules | Old breakout rules |
|---|---|---|
| Feb-Aug 2026 (design) | -0.01R over 420 trades | -0.17R over 237 trades |
| Sep-Dec 2026 (untouched test) | -0.13R over 20 finished trades (55 still open, +0.38R on paper) | -0.27R over 74 trades |

So the new rules lose much less, but they have **not** shown a profit yet. The old breakout
list is still shown as "Breakouts (old)" for reference. The Backtest tab updates this table
every Friday with the newest data.

## How the website updates

GitHub Actions (`.github/workflows/site.yml`) runs the scanner on GitHub's servers:

| When (IST, weekdays) | What |
|---|---|
| 19:10 | Evening scan: NSE end-of-day data (Yahoo history if NSE blocks), scores, watchlists |
| 09:15, then every 15 min to 15:15 | Latest prices, trade board moves and their alerts (Alerts tab, optional Telegram) |

GitHub can start scheduled runs late or skip them, so each run also starts the next one itself (`gh_site/chain.py`): about every 5 minutes in market hours, otherwise at the next 09:12 or 19:10 IST on a weekday. Prices come from Yahoo (may be delayed a few
minutes) until an Upstox token is added. The site is published with GitHub Pages.

## Settings (repository Settings -> Secrets and variables -> Actions)

| Name | Kind | What |
|---|---|---|
| `UPSTOX_ACCESS_TOKEN` | secret | Upstox Analytics Token (read-only, 1 year). Prices then come from Upstox. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | secrets | Optional Telegram messages for trade board moves |
| `CAPITAL`, `RISK_PER_TRADE_PCT` | variables | Position sizing (defaults 500000 and 1) |

Secrets are never shown on the site or in the code. Never paste them into a chat.

To run a scan now: Actions -> Scanner site -> Run workflow.

The full scanner guide (command line, Termux on Android, scoring rules) is in `SCANNER_GUIDE.md`.

## Fundamentals and demand

Each stock card and chart shows two short ratings, with the checks behind them under "Fundamentals, demand, evidence and score":

* **Fundamentals** (from NSE's quarterly results and quote data, refreshed weekly): profit growth vs the same quarter a year ago (10% or more), sales growth (8% or more), a profit in each of the last 4 quarters, yearly EPS growth when 8 quarters are available, and P/E (price / last 4 quarters' EPS) no more than 1.25x the middle P/E of its industry peers on this site. Strong = 4 or more checks passed, Fair = 2-3, Weak = 0-1.
* **Demand** (from end-of-day volume and delivery): delivery % above its usual level, delivered shares in the last 5 days vs the 20-day pace, volume vs average, up-day vs down-day volume over 20 days, and price above its 20-day average.

The lists have filters: All, Strong fundamentals, Strong demand, Both. In the Patterns tab a star marks strong fundamentals. The ratings are shown but are not part of the score or the trade board rules yet.

## Charts

Every stock on the site's lists has a candle chart (tap **Chart** on a card, a stock on the
trade board, or a stock in the Patterns tab). The chart draws what the scanner saw: the
consolidation box, range top, 50-day and 52-week highs, flag pole and flag, support line,
higher-high/higher-low trend lines, the 20- and 50-day averages, pattern markers, and the
trade levels (buy above, no-chase price, stop-loss, target). Pinch or use the buttons to zoom.

Tap **Lines & levels** on a chart to switch each trade level, average, volume and pattern
on or off (everything is on at first; your choice is remembered on your phone).

Time frames: daily, weekly and monthly come from NSE end-of-day data. 15-minute candles (about the last 20 sessions, with volume) come from Upstox for every stock that has a chart, and the 1-hour chart is joined from them. If Upstox fails, Yahoo Finance and then NSE's minute prices (no volume) are the backups. Charts use TradingView Lightweight Charts (Apache 2.0, `webapp/static/vendor/`).
