# Providers

Interface: `providers/base.py` (`MarketDataProvider`, `HttpProvider` with token-bucket rate limit, exponential backoff + jitter, timeouts, auth errors never retried, per-request audit hook, payload checksum for unchanged-data skipping).

* **demo** (default; automatic fallback when credentials are missing) - deterministic synthetic data, all names suffixed "(DEMO DATA)", `is_demo` stored on instruments/candles/alerts, dashboard banner, Telegram alerts prefixed "DEMO DATA".
* **csv_eod** - `<dir>/instruments.csv` + `<dir>/<EXCHANGE>/<SYMBOL>.csv`; use for licensed vendor exports or official bhavcopy you converted. Respect the data licence.
* **kite** - Zerodha Kite Connect REST (official API; needs your paid subscription). The access token expires daily and the adapter deliberately does **not** automate login (that would bypass 2FA). **Tested only against mocked HTTP; not exercised against the live service.**
* Not implemented yet: Upstox, Angel One, NSE/BSE file downloaders, announcements, financials (Phase 2). Do not scrape sites that forbid it, and do not bypass CAPTCHAs/authentication/rate limits.
