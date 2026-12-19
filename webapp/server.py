"""Phone website for the Smart Money Scanner.

    python -m webapp.server            (listens on port 7860, or $PORT)

Pages:
  /                 the phone dashboard
  /api/snapshot     end-of-day scores and watchlists (changes once a day)
  /api/live         live prices for the watchlist + status + recent alerts (small, polled)
  /api/rescan       POST: run the end-of-day scan again now
  /report           the full evening report (HTML)

If the APP_PASSWORD secret is set, every /api and /report call needs it
(the page asks once and keeps it in the phone's browser storage).
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from webapp.engine import Engine  # noqa: E402

log = logging.getLogger("webapp")
STATIC = Path(__file__).resolve().parent / "static"
ENGINE: Engine | None = None
PASSWORD = os.environ.get("APP_PASSWORD", "")

CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'")


class Handler(BaseHTTPRequestHandler):
    server_version = "SmartMoney/1"

    def log_message(self, fmt, *args):  # keep logs quiet (and free of query strings)
        log.debug("%s %s", self.command, urlparse(self.path).path)

    # ------------------------------------------------------------ helpers
    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, default=str).encode(), "application/json; charset=utf-8")

    def _authed(self) -> bool:
        if not PASSWORD:
            return True
        got = self.headers.get("X-App-Password", "")
        return hmac.compare_digest(got.encode(), PASSWORD.encode())

    # ------------------------------------------------------------ routes
    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/health":
            return self._json({"ok": True})
        if path == "/vendor/lightweight-charts.js":
            return self._send(200, (STATIC / "vendor" / "lightweight-charts.js").read_bytes(),
                              "text/javascript; charset=utf-8", "public, max-age=86400")
        if path.startswith("/api/") or path == "/report":
            if not self._authed():
                return self._json({"error": "password", "password_required": True}, 401)
        if path == "/api/config":
            return self._json({"password_required": bool(PASSWORD)})
        if path == "/api/snapshot":
            snap = ENGINE.snapshot
            return self._json({"snapshot": snap, "version": ENGINE.snapshot_version})
        if path == "/api/live":
            return self._json({"live": ENGINE.live(), "status": ENGINE.status()})
        if path == "/api/backtest":
            return self._json({"backtest": ENGINE.backtest(), "running": ENGINE.backtest_running})
        if path in ("/api/chart", "/api/chart-intraday"):
            from urllib.parse import parse_qs
            sym = (parse_qs(urlparse(self.path).query).get("s") or [""])[0]
            safe = "".join(ch for ch in sym if ch.isalnum() or ch in "-_&")
            sub = "charts" if path == "/api/chart" else "charts_intraday"
            p = ENGINE.settings().data_dir / sub / f"{safe}.json"
            if not safe or not p.exists():
                return self._json({"error": "no chart"}, 404)
            return self._send(200, p.read_bytes(), "application/json; charset=utf-8")
        if path == "/report":
            p = ENGINE.settings().reports_dir / "latest.html"
            if not p.exists():
                return self._send(404, b"No evening report yet - the first scan is still running.", "text/plain")
            return self._send(200, p.read_bytes(), "text/html; charset=utf-8")
        return self._send(404, b"Not found", "text/plain")

    def do_POST(self):  # noqa: N802
        path = urlparse(self.path).path
        if not self._authed():
            return self._json({"error": "password"}, 401)
        if path == "/api/rescan":
            ok = ENGINE.request_scan()
            return self._json({"ok": ok, "message": "Scan starts within 20 seconds" if ok else "A scan is already running"})
        if path == "/api/backtest":
            ok = ENGINE.request_backtest()
            return self._json({"ok": ok, "message": "Backtest started - it takes a few minutes" if ok else "A scan or backtest is already running"})
        if path == "/api/check-token":
            ENGINE.check_token(force=True)
            return self._json({"ok": ENGINE.token_state["ok"], "message": ENGINE.token_state["msg"]})
        return self._send(404, b"Not found", "text/plain")


def main() -> None:
    global ENGINE
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    root = Path(os.environ.get("APP_ROOT", ROOT))
    ENGINE = Engine(root)
    ENGINE.start()
    port = int(os.environ.get("PORT", "7860"))
    host = os.environ.get("HOST", "0.0.0.0")      # the phone start script uses 127.0.0.1 (only this phone)
    srv = ThreadingHTTPServer((host, port), Handler)
    log.info("Smart Money web app on port %s", port)
    srv.serve_forever()


if __name__ == "__main__":
    main()
