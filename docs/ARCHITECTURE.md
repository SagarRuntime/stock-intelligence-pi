# Architecture

```mermaid
flowchart LR
  subgraph Pi[Raspberry Pi 4 - always on]
    PG[(PostgreSQL 16<br/>data on USB HDD)]
    API[FastAPI backend]
    DASH[Streamlit dashboard]
    W[pi-worker: JobRunner + APScheduler]
    BK[backup / health cron]
  end
  subgraph Tower[Tower PC - optional]
    TW[tower worker<br/>CPU/GPU]
  end
  USER[Browser on LAN / Tailscale] --> DASH --> API --> PG
  W --> PG
  PROV[Market data provider<br/>demo / csv / Kite] --> W
  W -->|Telegram| TG[Telegram]
  TW -. outbound polling over HTTPS .-> API
  BK --> PG
```

**Key decisions**
* *PostgreSQL is the only state store; no Redis.* The queue is a table using `FOR UPDATE SKIP LOCKED` - fewer moving parts on a Pi, transactional with the data it modifies.
* *Dashboard -> API -> DB.* DB credentials never reach the browser-facing container; roles: `sip_owner` (DDL, migrations only), `sip_app` (DML only, enforced by migration 0002 and tested).
* *Tower polls, Pi never pushes.* Tower failure/absence cannot affect the Pi. Heavy jobs sit in `queue='tower'`; Pi jobs in `queue='pi'`.
* *Pure analytics.* `analytics/` has no DB/clock access so the identical code serves live scans and look-ahead-free backtests (tested: zones at bar *i* are identical with/without future bars).
* *Sync providers in worker threads, not asyncio:* the limit is the vendor's rate limit, not I/O concurrency; sync code is simpler to test (token-bucket limiter, retries, audit hooks are injectable).
* *Timestamps UTC at rest, IST at display;* daily candles are stored at 00:00 IST of the trading date (as UTC).
* *Decimal/NUMERIC* for prices; indicators use float64 (derived, not stored as truth).
* *Idempotency everywhere:* candle upsert PK, job `dedupe_key` partial unique index, alert `dedupe_key` unique, ingestion watermark with 5-day overlap healing.

## Entity relationships
```mermaid
erDiagram
  companies ||--o{ instruments : "ISIN shared by NSE+BSE listings"
  instruments ||--o{ candles : has
  instruments ||--o{ instrument_aliases : "symbol/ISIN history"
  instruments ||--o{ index_constituents : member_of
  instruments ||--o| watchlist : may_be
  instruments ||--o{ corporate_actions : has
  instruments ||--o{ indicators_daily : has
  instruments ||--o{ sr_zones : has
  instruments ||--o{ alert_events : triggers
  instruments ||--o{ alert_state : "per side"
  instruments ||--o{ ingestion_progress : watermark
  instruments ||--o{ data_quality_issues : flagged
  alert_events ||--o{ alert_outcomes : "1/5/20/60/120d (Phase 4)"
  users ||--o{ api_tokens : owns
  jobs }o--|| worker_heartbeats : "worker_id (soft)"
```

## Tables (25) and the indexes that serve real queries
| Table | Purpose | Key indexes / constraints (query served) |
|---|---|---|
| instruments | master | UQ(exchange,symbol,series); (priority,id) ingestion order; (isin); (sector) scanner filter; CHECK exchange/type/priority |
| candles | OHLCV | PK(instrument_id,timeframe,ts) = dedupe + latest-N scan; (timeframe,ts); CHECK high>=low, timeframe set |
| jobs | queue | partial `ix_jobs_claim`(queue,priority,available_at) WHERE pending/retry; partial lease index WHERE leased/running; partial UNIQUE dedupe_key for active jobs; CHECK status |
| alert_events | permanent trigger history | UQ(dedupe_key); (instrument_id,triggered_at); (trigger_type,triggered_at); partial index on unsent |
| sr_zones | zone snapshots | (instrument_id,calc_date,kind) scanner "latest zones" |
| indicators_daily | JSONB indicator values | PK(instrument_id,trade_date,ind_version) |
| alert_state | state machine | PK(instrument_id,side) |
| ingestion_progress | watermark/ETA | PK(instrument_id,dataset) |
| provider_state / provider_request_log | health, audit | (provider,requested_at) |
| data_quality_issues | DQ | UQ(instrument,type,date) |
| users / api_tokens / audit_log / system_settings / health_checks / backup_records / worker_heartbeats | ops | token_hash UNIQUE |
| corporate_actions, alert_outcomes, index_constituents, instrument_aliases, companies, watchlist | domain | status/type CHECKs; unique natural keys |

Phase 2 adds (planned, not present): financial_statements, ratios, ownership, dividends views; Phase 3: documents, extracted_facts (source excerpt/page/confidence/model/verification), embeddings (pgvector), sector tables.

## Configuration model
`Settings` (env `SIP_*`, secrets) vs `AppConfig` (`config/default.yaml` + DB `system_settings` overrides validated by Pydantic; e.g. `cluster_tolerance_pct` is rejected outside 0.5-1.5). Market hours/holidays: `config/holidays.yaml` via `MarketCalendar` (never hard-coded).

## Data-flow of one scan
`instrument_sync` -> enqueue `historical_price_download` per instrument (priority = 100 + instrument.priority*10) -> upsert candles + watermark -> enqueue `support_calculation` -> indicators + zones stored -> alert state machine -> `alert_events` (dedupe) -> `notify_pending` (every minute) -> Telegram.
