# Stock Intelligence Pi

Self-hosted **personal research and alerting** platform for NSE/BSE equities. Runs on a Raspberry Pi 4
(PostgreSQL + API + dashboard + workers) with an optional GPU "tower" worker for heavy document jobs (Phase 3).

> **Research tool only.** It never places trades. Scores, zones and alerts are analytical outputs, not
> investment advice and not guaranteed to be correct. Demo mode uses **synthetic** data, always labelled.

## Status (Phase 1 complete and tested; Phases 2-4 are NOT implemented)

| Area | Phase 1 (this release) | Later |
|---|---|---|
| Instrument master (NSE+BSE, ISIN sharing, priorities 1-7, aliases table) | yes | corporate-action adjustment engine (P2) |
| Providers: demo, csv_eod, Kite (mock-tested only) | yes | Upstox/Angel One/NSE files (P2) |
| Daily candles, idempotent upsert, watermarks, validation, DQ scan | yes | intraday collection (schema ready) |
| Indicators (SMA/EMA/RSI/MACD/ATR/BB/RelVol/52w/drawdown/gap/breakout/RS vs Nifty/anchored VWAP/Fib/volume profile) | yes | sector-index RS (P3) |
| Support/resistance zones + 0-100 score + alert state machine + Telegram | yes | |
| Job queue (SKIP LOCKED, leases, fencing, retry/backoff, dead-letter, graceful shutdown) | yes | tower claim API (P3) |
| Dashboard: Home, Scanner, Stock, Trigger history, Jobs, Health, Settings | yes | Sector/intelligence pages (P3) |
| Fundamentals, ownership, dividends calendar, screening filters | schema hooks only | **Phase 2** |
| PDF/OCR/LLM, customers/suppliers, sector intelligence | tower heartbeat skeleton | **Phase 3** |
| Outcome evaluation, backtesting | `alert_outcomes` table only | **Phase 4** |

## Quick start (details: `docs/INSTALL.md`)
```bash
git clone <repo> stock-intelligence-pi && cd stock-intelligence-pi
scripts/pi/check_prerequisites.sh
scripts/pi/prepare_usb_hdd.sh            # lists disks; re-run with /dev/sdX to format (typed confirmation)
scripts/pi/configure_storage.sh <UUID>   # mounts /mnt/stockdata safely, creates dirs
cp .env.example .env                     # set SIP_BIND_ADDR to the Pi's LAN IP; optional Telegram/provider
scripts/pi/deploy_pi.sh                  # generates secrets, builds, migrates, starts, installs backup/health cron
scripts/pi/health_check.sh
```
Open `http://<pi-ip>:8501`, sign in as `admin` (password printed once by deploy / in `.env`).

## Development / tests (no Docker needed)
```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
pytest                     # 122 tests incl. real PostgreSQL (embedded via pgserver) - see docs/VERIFICATION.md
ruff check .
```
Live/paid API tests are skipped unless `SIP_ALLOW_LIVE_TESTS=1`.

## Repository layout (changes from the suggested structure are deliberate)
`common/` shared config/logging/time/security/calendar · `database/` models + Alembic · `providers/` ·
`analytics/` pure indicator/zone/alert logic (no DB) · `backend/` FastAPI + services · `dashboard/` Streamlit (talks
to the API only, never to PostgreSQL) · `workers/` runner, `pi_worker/`, `tower_worker/` · `scripts/{pi,tower,backup}` ·
`docker/` · `config/` · `sample_data/` · `docs/` · `tests/`.
**Change vs the brief:** `common/` was added (shared code) and `database/models` is split `market.py`/`ops.py`;
`document_intelligence/` is an empty package reserved for Phase 3.

## Docs
`ARCHITECTURE.md` (design, ER model, indexes, decisions) · `INSTALL.md` · `STORAGE.md` · `ALGORITHMS.md` ·
`PROVIDERS.md` · `SECURITY.md` · `DISASTER_RECOVERY.md` · `VERIFICATION.md` (what was and was not tested).
