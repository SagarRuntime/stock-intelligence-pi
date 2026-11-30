# Security

* LAN-only by default: ports bind to `SIP_BIND_ADDR` (default 127.0.0.1); **PostgreSQL has no published port** and only SCRAM connections from private Docker ranges. Remote access: install Tailscale on the Pi (`curl -fsSL https://tailscale.com/install.sh | sh; sudo tailscale up`) and set `SIP_BIND_ADDR` to the Tailscale IP. Never port-forward 8000/8501 to the Internet; the dashboard is plain HTTP - put it behind Tailscale or a TLS reverse proxy for anything beyond a trusted LAN.
* bcrypt passwords (SHA-256 pre-hash, no 72-byte truncation); API tokens random 256-bit, only HMAC-SHA256 stored; login lockout after N failures; constant-time-ish unknown-user path; configurable session timeout; audit log for logins, settings, watchlist, job and user actions.
* Least-privilege DB roles; parameterised SQL everywhere (tested with injection strings); validated inputs (Pydantic, regexes, bounds); CSV export neutralises spreadsheet formulas; OpenAPI/docs disabled in production; logs redact tokens/passwords (Telegram URL tokens included).
* Secrets only in `.env` (mode 600, git-ignored, pre-commit hook refuses commits); backups never include `.env`.
* Streamlit XSRF protection enabled. Known limitation: session token lives in Streamlit server-side session state; terminate TLS in front of it on untrusted networks.
