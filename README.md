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

GitHub can start scheduled runs some minutes late. Prices come from Yahoo (may be delayed a few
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

## Charts

Every stock on the site's lists has a candle chart (tap **Chart** on a card, a stock on the
trade board, or a stock in the Patterns tab). The chart draws what the scanner saw: the
consolidation box, range top, 50-day and 52-week highs, flag pole and flag, support line,
higher-high/higher-low trend lines, the 20- and 50-day averages, pattern markers, and the
trade levels (buy above, no-chase price, stop-loss, target). Pinch or use the buttons to zoom.

Tap **Lines & levels** on a chart to switch each trade level, average, volume and pattern
on or off (everything is on at first; your choice is remembered on your phone).

Time frames: daily, weekly and monthly come from NSE end-of-day data. 15-minute and 1-hour
candles come from Upstox with volume once the `UPSTOX_ACCESS_TOKEN` secret is added. Without
it they are built from NSE's minute-by-minute prices (no volume); NSE gives only the latest
session, so the site saves each day and the history grows up to 10 sessions.
Charts use TradingView Lightweight Charts (Apache 2.0, `webapp/static/vendor/`).
