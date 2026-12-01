# Stock Intelligence Pi

> **Research tool only. Scores, zones and alerts are analytical outputs — NOT investment advice.**

Self-hosted Indian stock research and alerting platform for NSE/BSE equities.
Runs 24/7 on a **Raspberry Pi 4 (8 GB)** with an optional **Tower PC** (Windows + GPU) for LLM/OCR jobs.

---

## Setup in 2 commands

### 🍓 Raspberry Pi (fresh Raspberry Pi OS Lite 64-bit):
```bash
curl -fsSL https://raw.githubusercontent.com/SagarRuntime/stock-intelligence-pi/main/scripts/setup_pi.sh | bash
```

### 🪟 Tower PC (Windows — PowerShell as Administrator):
```powershell
irm https://raw.githubusercontent.com/SagarRuntime/stock-intelligence-pi/main/scripts/setup_tower_windows.ps1 | iex
```

---

## Architecture

```
Raspberry Pi 4 (8 GB, always on)          Tower PC (Windows, when on)
─────────────────────────────────          ──────────────────────────────────
PostgreSQL 16  (port 5432, LAN)  ◄──────── Streamlit dashboard (port 8501)
FastAPI        (port 8000, LAN)  ◄──────── Tower worker (LLM/OCR/PDF)
Pi Worker:                                 Ollama (RTX 4060, llama3.1:8b)
  • Price collection (Angel One / bhavcopy)
  • Instrument sync
  • ALL analysis: indicators, S/R zones,
    alert scoring, sector snapshots
  • Screener Excel ingestion
  • Telegram alerts
  • News / announcements
RAM target: ~1.5 GB total
```

**Pi does everything except LLM/OCR/PDF/embeddings.**
Tower only handles: `llm_extraction`, `pdf_extraction`, `ocr`, `embedding_generation`, `document_download`, `customer_supplier_extraction`.
When the Tower is off, the Pi continues collecting, analysing and alerting normally.

---

## Dashboard (runs on Tower)

Single-page, no login required (`SIP_LOCAL_ACCESS=true`):

| Section | What it shows |
|---|---|
| **Alert List** | Stocks near support, sorted by strength. Probability of moving up (research estimate). |
| **Recently Analysed** | All stocks with indicators computed. Filter by sector/exchange. |
| **Stock Details** | Candlestick chart + S/R zones, indicators, fundamentals, shareholding, news, alert history. |

---

## Manual setup (step by step)

### Pi

```bash
git clone https://github.com/SagarRuntime/stock-intelligence-pi.git
cd stock-intelligence-pi
cp .env.example .env && chmod 600 .env
nano .env   # set SIP_PROVIDER, passwords, Telegram token

# Start Pi stack (PostgreSQL + FastAPI + Pi Worker)
docker compose -f docker-compose.pi.yml --env-file .env run --rm migrate
docker compose -f docker-compose.pi.yml --env-file .env up -d
```

### Tower

```bash
cp .env.tower.example .env.tower && chmod 600 .env.tower
nano .env.tower   # set SIP_PI_IP, SIP_DATABASE_URL, SIP_WORKER_API_TOKEN

# Start Tower stack (Streamlit dashboard + Tower worker)
docker compose -f docker-compose.tower.yml --env-file .env.tower up -d
```

Open: **http://localhost:8501**

---

## Verify the stack

```bash
# On the Pi:
./scripts/verify_e2e.sh
```

Checks PostgreSQL, API, worker heartbeat, instruments, candles, zones, news, disk space.
Prints PASS/FAIL for each check and exits 0 if all pass.

---

## Key environment variables

### Pi (`.env`)

| Variable | Default | Description |
|---|---|---|
| `SIP_PROVIDER` | `demo` | `demo` / `angel_one` / `kite` / `nse_bhavcopy` |
| `SIP_PI_RAM_PROFILE` | `8gb` | PostgreSQL config profile (`4gb` or `8gb`) |
| `SIP_LOCAL_ACCESS` | `true` | Skip auth for local network access |
| `SIP_SCREENER_DIR` | `/data/market-data/screener` | Drop Screener.in `.xlsx` files here |
| `SIP_BIND_ADDR` | `0.0.0.0` | API bind address |
| `SIP_PI_DB_PORT` | `5432` | PostgreSQL LAN port |
| `TELEGRAM_BOT_TOKEN` | — | Telegram bot token for alerts |
| `TELEGRAM_CHAT_ID` | — | Telegram chat/channel ID |

### Tower (`.env.tower`)

| Variable | Description |
|---|---|
| `SIP_API_BASE_URL` | Pi API URL, e.g. `http://192.168.0.206:8000` |
| `SIP_DATABASE_URL` | Direct Pi PostgreSQL URL, e.g. `postgresql+psycopg://sip_app:PASSWORD@192.168.0.206:5432/stockintel` |
| `SIP_WORKER_API_TOKEN` | Worker token (create with `POST /api/auth/tokens` on Pi) |
| `OLLAMA_BASE_URL` | `http://host.docker.internal:11434` |
| `OLLAMA_MODEL` | `llama3.1:8b` |

---

## Screener.in fundamentals

1. Download company Excel from [screener.in](https://www.screener.in) (e.g. `RELIANCE.xlsx`)
2. Copy to the Pi's screener directory: `scp RELIANCE.xlsx pi@192.168.0.206:/mnt/stockdata/market-data/screener/`
3. The Pi worker ingests it automatically (weekly cron + on-demand via `screener_excel_sync` job)

---

## Useful commands

```bash
# Pi — view logs
docker compose -f docker-compose.pi.yml logs -f

# Pi — check job queue
curl http://localhost:8000/api/jobs | jq '.[] | {type:.job_type, status:.status}'

# Pi — trigger manual analysis for all instruments
curl -X POST http://localhost:8000/api/jobs \
  -H "X-Local-Access: 1" \
  -H "Content-Type: application/json" \
  -d '{"job_type":"support_calculation","priority":100}'

# Tower — view logs
docker compose -f docker-compose.tower.yml --env-file .env.tower logs -f

# Tower — restart dashboard
docker compose -f docker-compose.tower.yml --env-file .env.tower restart dashboard
```

---

## Feature status

| Feature | Status |
|---|---|
| NSE + BSE instrument master | ✅ |
| Daily candle ingestion (demo / CSV / Angel One / Kite) | ✅ |
| Technical indicators: SMA, EMA, RSI, MACD, ATR, Bollinger, VWAP, Fibonacci, volume profile | ✅ |
| Support & resistance zones (0–100 strength score) | ✅ |
| Alert state machine + Telegram notifications | ✅ |
| Database-backed job queue (atomic, retry, backoff) | ✅ |
| FastAPI backend + audit log | ✅ |
| Simplified single-page Streamlit dashboard | ✅ |
| Fundamentals, ownership, dividends (Screener Excel) | ✅ |
| News / announcements (RSS) | ✅ |
| Sector snapshots | ✅ |
| Backtesting + outcome evaluation | ✅ |
| PDF / OCR / LLM extraction (Tower) | ✅ |
| Embeddings + semantic search (Tower) | ✅ |

---

## License

MIT — see [LICENSE](LICENSE).
