# 📈 Stock Intelligence Pi

> **Research tool only. This software does not execute trades. Scores, zones and alerts are
> analytical outputs — not investment advice and not guaranteed to be correct.**

Self-hosted Indian stock research and alerting platform for **NSE/BSE equities**.
Runs 24/7 on a **Raspberry Pi 4** with an optional **Tower PC** (Windows/Linux + GPU) for heavy
document processing jobs.

[![Phase](https://img.shields.io/badge/Phase-1%20complete-green)]()
[![Python](https://img.shields.io/badge/Python-3.11%2B-blue)]()
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-blue)]()
[![License](https://img.shields.io/badge/License-MIT-yellow)]()

---

## What it does

| Feature | Status |
|---|---|
| NSE + BSE instrument master (ISIN sharing, priorities, aliases) | ✅ Phase 1 |
| Daily candle ingestion (demo / CSV / Kite Connect) | ✅ Phase 1 |
| Technical indicators: SMA, EMA, RSI, MACD, ATR, Bollinger, VWAP, Fibonacci, volume profile | ✅ Phase 1 |
| Support & resistance zones with 0–100 strength score | ✅ Phase 1 |
| Alert state machine + Telegram notifications | ✅ Phase 1 |
| Database-backed job queue (atomic claims, leases, retry/backoff) | ✅ Phase 1 |
| FastAPI backend with token auth + audit log | ✅ Phase 1 |
| Streamlit dashboard (Home, Scanner, Stock, Triggers, Jobs, Health, Settings) | ✅ Phase 1 |
| USB HDD setup, backup/restore, health-check scripts | ✅ Phase 1 |
| Tower PC worker (heartbeat + GPU detection) | ✅ Phase 1 skeleton |
| Fundamentals, ownership, dividends, corporate actions | 🔜 Phase 2 |
| PDF/OCR/LLM, company intelligence, sector pages | 🔜 Phase 3 |
| Backtesting, strategy comparison, outcome evaluation | 🔜 Phase 4 |

---

## Quick deploy

### 🍓 Raspberry Pi (production server)

```bash
# SSH into your Pi, then:
curl -fsSL https://raw.githubusercontent.com/SagarRuntime/stock-intelligence-pi/main/scripts/deploy_rpi.sh | bash
```

Or manually:
```bash
git clone https://github.com/SagarRuntime/stock-intelligence-pi.git
cd stock-intelligence-pi
chmod +x scripts/deploy_rpi.sh
./scripts/deploy_rpi.sh
```

### 🪟 Windows (development or standalone server)

```powershell
git clone https://github.com/SagarRuntime/stock-intelligence-pi.git
cd stock-intelligence-pi
.\scripts\deploy_windows.ps1              # localhost only
.\scripts\deploy_windows.ps1 -LanAccess  # accessible from other devices on LAN
```

### 🍎 macOS / 🐧 Linux (development or standalone server)

```bash
git clone https://github.com/SagarRuntime/stock-intelligence-pi.git
cd stock-intelligence-pi
chmod +x scripts/deploy_mac_linux.sh
./scripts/deploy_mac_linux.sh             # localhost only
./scripts/deploy_mac_linux.sh --lan       # accessible from other devices on LAN
```

After any deploy, open **http://127.0.0.1:8501** (or the LAN IP shown) and sign in as `admin`.
The password is printed once and saved in `.env`.

---

## PC ↔ Raspberry Pi communication

```
Your PC / Phone
      │
      │  http://<PI_LAN_IP>:8501   (dashboard)
      ▼
┌─────────────────────────────────────┐
│  Raspberry Pi 4  (always on)        │
│  192.168.1.10 (example)             │
│                                     │
│  PostgreSQL  ←  FastAPI (:8000)     │
│                    ↑                │
│              Pi Worker              │
└─────────────────────────────────────┘
         ↑  outbound polling only
         │  (Pi never calls Tower)
┌─────────────────────────────────────┐
│  Tower PC  (optional, GPU)          │
│  Tower Worker → polls Pi API        │
└─────────────────────────────────────┘
```

**The Tower always calls the Pi. The Pi never calls the Tower.**
If the Tower is off, the Pi continues normally.

### Set up the Tower worker

**Step 1 — Get a worker token (on the Pi):**
```bash
# Replace <ADMIN_TOKEN> with the token from login
curl -X POST "http://192.168.1.10:8000/api/auth/tokens?name=tower" \
  -H "Authorization: Bearer <ADMIN_TOKEN>"
# Save the returned token — shown only once
```

**Step 2 — Deploy on Windows Tower:**
```powershell
.\scripts\tower\install_tower_windows.ps1 `
  -PiApiUrl "http://192.168.1.10:8000" `
  -WorkerToken "sip_xxxxxxxxxxxx"
```

**Step 3 — Deploy on Linux Tower:**
```bash
SIP_PI_API_URL=http://192.168.1.10:8000 \
SIP_WORKER_API_TOKEN=sip_xxxxxxxxxxxx \
./scripts/tower/install_tower_linux.sh
```

**Step 4 — Verify:**
Open the Pi dashboard → System Health → Workers.
The tower should appear as **online**.

> 📖 Full guide: [docs/TOWER_SETUP.md](docs/TOWER_SETUP.md)

---

## Accessing from outside your home (Tailscale)

```bash
# On the Pi
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
# Note the Tailscale IP (e.g. 100.64.x.x)

# Update .env on the Pi
nano .env
# Set: SIP_BIND_ADDR=100.64.x.x
# Set: SIP_DASHBOARD_URL=http://100.64.x.x:8501
docker compose -f docker-compose.pi.yml --env-file .env up -d
```

Install Tailscale on your phone/laptop → access `http://100.64.x.x:8501` from anywhere.
**Do not port-forward 8000/8501 to the Internet** — the dashboard uses plain HTTP.

---

## Repository structure

```
stock-intelligence-pi/
├── backend/                FastAPI app
│   ├── main.py             Application entry point
│   ├── deps.py             Auth dependencies
│   ├── schemas.py          Pydantic request/response models
│   ├── routers/
│   │   ├── auth.py         Login, logout, token management
│   │   ├── data.py         Instruments, candles, zones, alerts, scanner, jobs, settings
│   │   └── workers.py      Tower worker heartbeat endpoint
│   └── services/
│       ├── ingestion.py    Instrument sync + candle upsert + watermarks
│       ├── analysis.py     Indicators + zones + alert engine (persists to DB)
│       ├── jobs.py         Job queue operations (claim, renew, complete, fail...)
│       ├── notify.py       Telegram + ntfy notification dispatch
│       ├── health.py       Storage, DB, temperature, worker, backup checks
│       └── dataquality.py  Missing candle, outlier, stale data detection
│
├── analytics/              Pure Python — no DB, no clock (testable, look-ahead-free)
│   ├── indicators.py       SMA/EMA/RSI/MACD/ATR/BB/VWAP/Fib/volume profile
│   ├── support.py          S/R zone engine with 0-100 strength scoring
│   └── alert_rules.py      Alert state machine (NEUTRAL→APPROACHING→IN_ZONE→...)
│
├── common/                 Shared utilities
│   ├── config.py           Settings (env vars) + AppConfig (YAML/DB tunables)
│   ├── logging.py          Structured JSON logging with secret redaction
│   ├── timeutil.py         UTC storage, IST display
│   ├── market_calendar.py  Exchange calendar (never hard-coded market hours)
│   └── security.py         bcrypt passwords, HMAC tokens, constant-time compare
│
├── database/
│   ├── models/
│   │   ├── market.py       Instruments, candles, zones, indicators, corporate actions
│   │   └── ops.py          Jobs, alerts, users, tokens, provider state, audit, health
│   ├── migrations/         Alembic (2 migrations: schema + least-privilege grants)
│   └── session.py          SQLAlchemy engine + session factory
│
├── dashboard/              Streamlit (talks to API only, never to PostgreSQL)
│   ├── app.py              Login gate + navigation
│   ├── api_client.py       HTTP client wrapper
│   ├── common.py           Shared helpers, demo banner, IST formatting
│   └── views/              home, scanner, stock, triggers, jobs, health, settings
│
├── workers/
│   ├── runner.py           Generic job runner (lease, renew, graceful shutdown)
│   ├── pi_worker/
│   │   ├── handlers.py     instrument_sync, historical_price_download, support_calculation...
│   │   ├── scheduler.py    APScheduler (enqueues jobs; never runs them directly)
│   │   └── main.py         Pi worker entrypoint
│   └── tower_worker/
│       └── main.py         Tower worker (Phase 1: heartbeat + GPU detection)
│
├── providers/
│   ├── base.py             Interface + HTTP plumbing (rate limit, retry, audit)
│   ├── demo.py             Deterministic synthetic data (always labelled DEMO)
│   ├── csv_eod.py          CSV files from licensed vendors / official bhavcopy
│   ├── kite.py             Zerodha Kite Connect REST adapter
│   └── factory.py          Builds the right provider from settings
│
├── scripts/
│   ├── deploy_windows.ps1  One-command Windows deploy
│   ├── deploy_mac_linux.sh One-command macOS/Linux deploy
│   ├── deploy_rpi.sh       One-command Raspberry Pi deploy
│   ├── pi/                 HDD setup, health check, update, install Docker
│   ├── tower/              Tower install (Linux + Windows PS1), GPU check, health
│   └── backup/             backup_database.sh, restore_database.sh
│
├── docker/
│   ├── Dockerfile          Single image for backend + dashboard + pi-worker
│   ├── Dockerfile.tower    Tower worker image
│   └── postgres/           pg-4gb.conf, pg-8gb.conf, pg_hba.conf, init/01-roles.sh
│
├── config/
│   ├── default.yaml        Default tunables (all configurable from dashboard)
│   └── holidays.yaml       NSE/BSE trading holidays (update yearly from exchange circular)
│
├── sample_data/
│   └── demo_instruments.yaml  37 synthetic NSE/BSE instruments for demo mode
│
├── tests/                  122 tests (real PostgreSQL via pgserver, no Docker needed)
│
├── docs/
│   ├── ARCHITECTURE.md     Design decisions, ER model, table/index reference
│   ├── INSTALL.md          Step-by-step Pi installation
│   ├── STORAGE.md          USB HDD guide, safety layers, SMART monitoring
│   ├── ALGORITHMS.md       Indicator and zone scoring documentation
│   ├── PROVIDERS.md        Data provider guide and rules
│   ├── SECURITY.md         Auth, secrets, network hardening
│   ├── DISASTER_RECOVERY.md Backup/restore procedures for every failure scenario
│   ├── TOWER_SETUP.md      PC ↔ Pi communication guide
│   └── VERIFICATION.md     Honest test coverage statement
│
├── docker-compose.pi.yml   Pi stack (postgres, migrate, backend, dashboard, pi-worker)
├── docker-compose.tower.yml Tower worker stack
├── .env.example            Environment template (copy to .env, never commit .env)
├── requirements.txt        Runtime dependencies
├── requirements-dev.txt    Dev + test dependencies
├── pyproject.toml          pytest + ruff config
└── LICENSE                 MIT
```

---

## Configuration

All secrets live in `.env` (never committed). Tunables live in `config/default.yaml`
and can be overridden at runtime from the dashboard Settings page.

### Key `.env` settings

| Variable | Description | Default |
|---|---|---|
| `SIP_BIND_ADDR` | IP to bind API/dashboard | `127.0.0.1` |
| `SIP_HOST_DATA_ROOT` | USB HDD mount point | `/mnt/stockdata` |
| `SIP_PI_RAM_PROFILE` | `4gb` or `8gb` | `4gb` |
| `SIP_PROVIDER` | `demo` / `kite` / `csv_eod` | `demo` |
| `SIP_TELEGRAM_BOT_TOKEN` | From @BotFather | _(empty = no push alerts)_ |
| `SIP_TELEGRAM_CHAT_ID` | Your Telegram chat ID | _(empty)_ |
| `SIP_KITE_API_KEY` | Zerodha Kite Connect key | _(empty → demo mode)_ |
| `SIP_KITE_ACCESS_TOKEN` | Kite access token (daily) | _(empty → demo mode)_ |
| `SIP_REQUIRE_STORAGE_MARKER` | `false` for Mac/Windows dev | `true` |

### Telegram setup

1. Message **@BotFather** on Telegram → `/newbot` → copy the token
2. Message **@userinfobot** → copy your numeric chat ID
3. Add both to `.env`
4. Restart: `docker compose -f docker-compose.pi.yml --env-file .env restart pi-worker`

### Real data provider (Kite Connect)

1. Subscribe to [Kite Connect API](https://kite.trade/) (paid, ~₹2000/month)
2. Set `SIP_KITE_API_KEY` and `SIP_KITE_ACCESS_TOKEN` in `.env`
3. The access token expires daily — update it each morning and restart the worker
4. Without credentials the system automatically falls back to demo mode

---

## Development

```bash
# Clone and set up
git clone https://github.com/SagarRuntime/stock-intelligence-pi.git
cd stock-intelligence-pi
python3 -m venv venv && source venv/bin/activate   # Windows: .\venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

# Run tests (uses embedded PostgreSQL — no Docker needed)
export OPENBLAS_NUM_THREADS=1   # prevents numpy spawning many threads
pytest

# Lint
ruff check .

# Run API locally (demo mode, no Docker)
SIP_ENV=test SIP_REQUIRE_STORAGE_MARKER=false SIP_PROVIDER=demo \
  uvicorn backend.main:app --reload --port 8000
```

---

## Hardware requirements

### Raspberry Pi (server)

| Component | Minimum | Recommended |
|---|---|---|
| Model | Pi 4 Model B 4 GB | Pi 4 Model B 8 GB |
| Storage (OS) | 16 GB microSD (Class 10) | 32 GB microSD (A2) |
| Storage (data) | 500 GB USB HDD | 1 TB USB HDD |
| Power supply | Official 5.1V/3A USB-C | Official 5.1V/3A USB-C |
| USB cable (HDD) | Good quality USB 3, short | Anker/Ugreen USB 3 |

> ⚠️ **USB HDD power warning:** Portable 2.5" HDDs can draw ~1A at spin-up.
> The Pi's USB ports may brown out → database corruption.
> Use the official Pi PSU and a powered USB hub if the drive is unstable.

### Tower PC (optional)

| Component | Minimum | Recommended |
|---|---|---|
| GPU | Any NVIDIA (Phase 3) | RTX 4060 16 GB VRAM |
| RAM | 8 GB | 16 GB |
| OS | Windows 11 + Docker Desktop | Ubuntu 22.04 + Docker |

---

## Useful commands

```bash
# All commands run from the repo directory on the Pi (or your PC)

# View live logs
docker compose -f docker-compose.pi.yml logs -f

# View logs for one service
docker compose -f docker-compose.pi.yml logs -f pi-worker

# Check service status
docker compose -f docker-compose.pi.yml ps

# Stop everything
docker compose -f docker-compose.pi.yml down

# Restart a single service
docker compose -f docker-compose.pi.yml restart pi-worker

# Run a manual backup
docker compose -f docker-compose.pi.yml exec postgres \
  pg_dump -U postgres -d stockintel -Fc -Z 6 \
  > /mnt/stockdata/backups/daily/manual_$(date +%Y%m%d).dump

# Check Pi health (run on the Pi)
./scripts/pi/health_check.sh

# Update to latest version
./scripts/pi/update_application.sh

# Check tower worker (run on the Tower)
./scripts/tower/worker_health.sh        # Linux
.\scripts\tower\worker_health.ps1       # Windows
```

---

## Troubleshooting

| Problem | Solution |
|---|---|
| Dashboard not accessible from PC | Set `SIP_BIND_ADDR=<PI_LAN_IP>` in `.env`, restart |
| PostgreSQL won't start on Pi | Check HDD: `mountpoint /mnt/stockdata` |
| `docker: permission denied` | Log out and back in (docker group), or `newgrp docker` |
| Pi IP changes after reboot | Set a DHCP reservation on your router by MAC address |
| Tower shows OFFLINE | Check `docker compose -f docker-compose.tower.yml ps` on Tower |
| No alerts received | Check Telegram token/chat ID in `.env`; check `docker compose logs pi-worker` |
| Demo mode banner showing | Set `SIP_PROVIDER=kite` with valid credentials in `.env` |
| Build fails on Pi (out of memory) | Add swap: `sudo dphys-swapfile swapoff && sudo sed -i 's/CONF_SWAPSIZE=.*/CONF_SWAPSIZE=2048/' /etc/dphys-swapfile && sudo dphys-swapfile setup && sudo dphys-swapfile swapon` |

---

## Docs

| Document | Contents |
|---|---|
| [INSTALL.md](docs/INSTALL.md) | Step-by-step Pi installation |
| [TOWER_SETUP.md](docs/TOWER_SETUP.md) | PC ↔ Pi communication, Tailscale, network diagram |
| [STORAGE.md](docs/STORAGE.md) | USB HDD guide, safety layers, SMART monitoring |
| [ALGORITHMS.md](docs/ALGORITHMS.md) | Indicator and zone scoring documentation |
| [PROVIDERS.md](docs/PROVIDERS.md) | Data provider guide and rules |
| [SECURITY.md](docs/SECURITY.md) | Auth, secrets, network hardening |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Design decisions, ER model, table/index reference |
| [DISASTER_RECOVERY.md](docs/DISASTER_RECOVERY.md) | Backup/restore for every failure scenario |
| [VERIFICATION.md](docs/VERIFICATION.md) | Honest test coverage statement |

---

## License

MIT — see [LICENSE](LICENSE).

> This software is for **personal research and alerting only**.
> It does not execute trades. Its outputs are not investment advice.
