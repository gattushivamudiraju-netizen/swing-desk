# Smart Money Swing Desk

A phone-friendly website for an NSE swing-trading scanner. It looks for footprints of
institutional buying (volume, delivery %, price action, bulk/block deals, F&O open interest,
relative strength), scores stocks out of 100, and tracks the shortlist on a trade board:
Watching -> Entered (price crossed the entry trigger) -> Target hit / Stop-loss hit / Expired.
It also has a money simulator (practice trades with virtual money, saved in your browser)
and a backtest of the same rules on past data.

> **Research tool, not investment advice.** Exchange data shows what traded, never who bought
> or why. A high score can still fail. This site only shows alerts and paper tracking; it never
> places orders.

## How the website updates

GitHub Actions (`.github/workflows/site.yml`) runs the scanner on GitHub's servers:

| When (IST, weekdays) | What |
|---|---|
| 19:10 | Evening scan: NSE end-of-day data (Yahoo history if NSE blocks), scores, watchlists |
| 09:15, then every 15 min to 15:15 | Latest prices, trade board moves, breakout alerts (Alerts tab, optional Telegram) |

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
