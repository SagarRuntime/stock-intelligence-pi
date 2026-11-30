# What was verified, and what was not (Phase 1 batch)

**Executed in a development sandbox (no Docker, no Raspberry Pi, no internet):**
* Full suite once, mid-development: **106 passed, 1 skipped** (live-API test, skipped by design). Real PostgreSQL 16 (embedded via `pgserver`) - includes `FOR UPDATE SKIP LOCKED` concurrency, migrations up/down/up, model-vs-migration drift check, least-privilege grants, pg_dump -> pg_restore -> row-count verification.
* After that, tests were added/refactored (dashboard render tests, config-file tests, demo-candle regression, scratch-DB fixtures). The suite now collects **122 tests**. Those files were re-run **individually and passed**: indicators/support/alert rules/providers/demo/security/calendar/health (76), dashboard (9), config files (5), migrations + backup/restore (6), ingestion (6), API (17).
* **NOT re-run green in a single final pass:** `test_job_queue.py` (11 of 14 passed; 3 aborted with `can't start new thread`) and `test_e2e.py` (1 of 2; the other hit `could not fork`). Cause is the sandbox, not the code: earlier test runs left ~78 orphaned zombie processes the sandbox's PID 1 never reaps, and it caps the cgroup at 100 PIDs, leaving ~15 for a Postgres tree plus threads. These same tests passed earlier in the full run. **Please run `pytest` once on your machine; if any of them fail there, that is a real bug I have not seen.**
* End-to-end smoke (real uvicorn + pi-worker processes against embedded Postgres, production env): API reachable, docs hidden, login, 36/36 instruments ingested with 0 failures, scanner returned scripted demo symbols, alerts stored flagged `is_demo`, watchlist add, clean SIGTERM shutdown.
* `ruff check .` clean. Every `*.sh` passes `bash -n` (also asserted by a test).

**Written but never executed anywhere:** all Docker/Compose files (only YAML-parsed and asserted: no published Postgres port, `create_host_path:false`), the Dockerfiles (never built, incl. arm64), `scripts/pi/*.sh` and `scripts/backup/*.sh` (need Docker, a USB disk and root), `install_tower_*.sh/.ps1`, systemd/cron units, `smartctl` handling, Kite adapter against the real service (mock HTTP only), Telegram against the real API (mock transport only), Streamlit in a real browser/mobile (only headless AppTest). Expect some first-run fixes on the Pi - report the exact error text.

**Known limitations / honest gaps**
* Demo prices are synthetic and three symbols are deliberately scripted to sit near support so the alert flow can be demonstrated.
* Support-strength weights are a transparent heuristic, uncalibrated until Phase 4 backtests.
* Holiday file lists only fixed-date holidays; add the exchange's floating holidays yearly.
* Dashboard is HTTP; use LAN/Tailscale or add TLS.
* Phases 2-4 (fundamentals, ownership, dividends, PDF/OCR/LLM, sector intelligence, backtesting) are not implemented; the dashboard says so instead of faking pages.
