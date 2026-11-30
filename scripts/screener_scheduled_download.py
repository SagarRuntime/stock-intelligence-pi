#!/usr/bin/env python3
"""
scripts/screener_scheduled_download.py
=======================================
Runs continuously, downloading 4-5 Screener.in Excel files per hour.
Tracks progress in a state file so it resumes after restart.

Usage:
    # Run in background on the Pi (keeps going until all stocks done):
    nohup python3 scripts/screener_scheduled_download.py &

    # Or run as a cron job every hour:
    0 * * * * cd ~/stock-intelligence-pi && python3 scripts/screener_scheduled_download.py --batch-only

    # Check progress:
    cat /mnt/stockdata/market-data/screener/.progress.json

    # Reset and start over:
    python3 scripts/screener_scheduled_download.py --reset

Environment variables (set in .env):
    SCREENER_EMAIL=your@email.com
    SCREENER_PASSWORD=yourpassword
    SIP_SCREENER_DIR=/mnt/stockdata/market-data/screener
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("screener_sched")

# ── Full symbol list (Nifty 500 + extras) ────────────────────────────────────
ALL_SYMBOLS = [
    # Nifty 50 (priority 1)
    "RELIANCE","TCS","HDFCBANK","INFY","ICICIBANK","HINDUNILVR","ITC","SBIN",
    "BHARTIARTL","KOTAKBANK","LT","AXISBANK","ASIANPAINT","MARUTI","SUNPHARMA",
    "TITAN","BAJFINANCE","WIPRO","ULTRACEMCO","NESTLEIND","POWERGRID","NTPC",
    "TECHM","HCLTECH","TATAMOTORS","TATASTEEL","JSWSTEEL","ONGC","COALINDIA",
    "BAJAJFINSV","ADANIENT","ADANIPORTS","GRASIM","DIVISLAB","DRREDDY",
    "CIPLA","EICHERMOT","HEROMOTOCO","BPCL","BRITANNIA","APOLLOHOSP",
    "TATACONSUM","HINDALCO","INDUSINDBK","SBILIFE","HDFCLIFE","M&M",
    "VEDL","UPL","BAJAJ-AUTO",
    # Nifty Next 50
    "DMART","PIDILITIND","BANKBARODA","GAIL","HAL","DABUR","SIEMENS","HAVELLS",
    "MUTHOOTFIN","CHOLAFIN","TORNTPHARM","BERGEPAINT","COLPAL","MARICO",
    "GODREJCP","AMBUJACEM","SHREECEM","INDIGO","TRENT","NAUKRI","ZOMATO",
    "IRCTC","CONCOR","RECLTD","PFC","NHPC","SJVN","IRFC","RVNL","RAILTEL",
    "HUDCO","NBCC","BHEL","SAIL","NMDC","MOIL","NALCO","HINDCOPPER",
    "ADANIGREEN","ADANITRANS","ADANIPOWER","TATAPOWER","TORNTPOWER","CESC",
    # Nifty 200
    "MPHASIS","ASHOKLEY","FEDERALBNK","KPITTECH","PERSISTENT","COFORGE",
    "LTTS","ZYDUSLIFE","ALKEM","AUROPHARMA","BIOCON","GLENMARK","IPCALAB",
    "LUPIN","NATCOPHARM","PFIZER","ABBOTINDIA","AJANTPHARM","GRANULES",
    "LAURUSLABS","JUBLPHARMA","ERIS","INDIAMART","INFOEDGE","MATRIMONY",
    "HAPPYMINDS","TANLA","MASTEK","ZENSAR","CYIENT","KFINTECH","CAMS",
    "CDSL","BSE","MCX","PAGEIND","WHIRLPOOL","VOLTAS","BLUESTARCO",
    "SYMPHONY","CROMPTON","POLYCAB","HAVELLS","VGUARD","BAJAJELEC",
    "AMBER","DIXON","KAYNES","ELGIEQUIP","GRINDWELL","CUMMINSIND","THERMAX",
    "GREENPANEL","CENTURYPLY","ASTRAL","PRINCEPIPE","SUPREMEIND","NILKAMAL",
    "BALRAMCHIN","RENUKA","DEEPAKNTR","AARTI","VINATI","NAVINFLUOR","SRF",
    "ATUL","BASF","AKZOINDIA","KANSAINER","BERGER","BLUEDART","GATI",
    "ALLCARGO","GATEWAY","AEGISLOG","MAHINDCIE","ENDURANCE","SUPRAJIT",
    "MINDA","MOTHERSON","BOSCHLTD","EXIDEIND","AMARAJABAT","CEATLTD",
    "APOLLOTYRE","MRF","BALKRISIND","TVSSRICHAK","GABRIEL","JAMNA","SUBROS",
    "SCHAEFFLER","SKF","TIMKEN","NRB","GREAVESCOT","ESCORTS","FORCEMOT",
    "TIINDIA","WABCOINDIA","SHRIRAMFIN","BAJAJFINSV","MANAPPURAM","IIFL",
    "PNBHOUSING","CANFINHOME","LICHSGFIN","REPCO","APTUS","HOMEFIRST",
    "AAVAS","CREDITACC","SPANDANA","ARMAN","UJJIVAN","EQUITAS","SURYODAY",
    "IDFC","IDFCFIRSTB","RBLBANK","DCBBANK","KTKBANK","CSBBANK","SOUTHBANK",
    "BANDHANBNK","AUBANK","FINOPB","JKBANK","KARURVYSYA","CITYUNIONBANK",
    # Nifty 500 extras
    "ZEEL","SUNTV","PVRINOX","INOXWIND","SUZLON","RPOWER","JPPOWER",
    "TORNTPOWER","CESC","NHPC","SJVN","IRFC","RVNL","RAILTEL","HUDCO",
    "NBCC","BHEL","SAIL","NMDC","MOIL","NALCO","HINDCOPPER","KIOCL",
    "GMRINFRA","ADANIGREEN","ADANITRANS","ADANIPOWER","TATAPOWER",
    "LICI","GICRE","NIACL","STARHEALTH","MAXHEALTH","FORTIS","METROPOLIS",
    "LALPATHLAB","THYROCARE","KRBL","AVANTIFEED","TRIDENT","RAYMOND",
    "ARVIND","WELSPUNIND","VARDHMAN","NIITLTD","MFSL","CHOLAFIN",
]

# Remove duplicates preserving order
ALL_SYMBOLS = list(dict.fromkeys(ALL_SYMBOLS))

BATCH_SIZE   = 4          # downloads per run
BATCH_JITTER = 1          # ±1 extra download randomly (so 4-5)
MIN_DELAY    = 12.0       # seconds between downloads (5/hour = 12s apart)
MAX_DELAY    = 18.0       # add jitter to look more human
RETRY_AFTER  = 24         # hours before retrying a failed symbol


def load_env():
    repo = Path(__file__).resolve().parent.parent
    env_file = repo / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip())


def get_output_dir() -> Path:
    d = Path(os.environ.get("SIP_SCREENER_DIR",
                             "/mnt/stockdata/market-data/screener"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_state(output_dir: Path) -> dict:
    state_file = output_dir / ".progress.json"
    if state_file.exists():
        try:
            return json.loads(state_file.read_text())
        except Exception:
            pass
    return {
        "started_at": datetime.now().isoformat(),
        "completed": [],      # symbols successfully downloaded
        "failed": {},         # symbol -> {"reason": ..., "at": ...}
        "skipped": [],        # symbols not found on screener
        "total_downloads": 0,
        "last_run": None,
    }


def save_state(output_dir: Path, state: dict) -> None:
    state_file = output_dir / ".progress.json"
    state["last_run"] = datetime.now().isoformat()
    state_file.write_text(json.dumps(state, indent=2))


def pending_symbols(state: dict, output_dir: Path) -> list[str]:
    """Return symbols not yet downloaded, not permanently skipped, retry failed after 24h."""
    done = set(state["completed"]) | set(state["skipped"])
    # Also count files that exist on disk (in case state was reset)
    done |= {p.stem for p in output_dir.glob("*.xlsx")}
    now = datetime.now()
    retry_cutoff = now - timedelta(hours=RETRY_AFTER)
    pending = []
    for sym in ALL_SYMBOLS:
        if sym in done:
            continue
        if sym in state["failed"]:
            failed_at = datetime.fromisoformat(state["failed"][sym]["at"])
            if failed_at > retry_cutoff:
                continue  # too recent, skip for now
        pending.append(sym)
    return pending


def print_progress(state: dict, output_dir: Path) -> None:
    done = len(state["completed"]) + len({p.stem for p in output_dir.glob("*.xlsx")})
    done = min(done, len(ALL_SYMBOLS))
    total = len(ALL_SYMBOLS)
    pct = done / total * 100 if total else 0
    bar = "█" * int(pct / 5) + "░" * (20 - int(pct / 5))
    print(f"\n  Progress: [{bar}] {done}/{total} ({pct:.0f}%)")
    print(f"  Failed:   {len(state['failed'])} | Skipped: {len(state['skipped'])}")
    print(f"  Downloads this session: {state['total_downloads']}")
    if state["last_run"]:
        print(f"  Last run: {state['last_run']}")
    pending = pending_symbols(state, output_dir)
    if pending:
        eta_hours = len(pending) * (MIN_DELAY + 2) / 3600 * (3600 / (BATCH_SIZE * MIN_DELAY))
        print(f"  Remaining: {len(pending)} symbols (~{eta_hours:.0f}h at {BATCH_SIZE}/hour)\n")
    else:
        print("  ✅ All symbols downloaded!\n")


def download_batch(symbols: list[str], output_dir: Path,
                   email: str, password: str) -> dict[str, str]:
    """Download a batch using Playwright. Returns {symbol: status}."""
    try:
        from playwright.sync_api import TimeoutError as PWTimeout
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.error("Playwright not installed. Run: pip install playwright && playwright install chromium")
        return {s: "fail:no_playwright" for s in symbols}

    results: dict[str, str] = {}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            accept_downloads=True,
        )
        page = ctx.new_page()

        # Login
        try:
            page.goto("https://www.screener.in/login/", timeout=30000)
            page.fill('input[name="username"]', email)
            page.fill('input[name="password"]', password)
            page.click('button[type="submit"]')
            page.wait_for_url("**/dash/**", timeout=15000)
        except PWTimeout:
            if "login" in page.url:
                log.error("Login failed — check credentials")
                browser.close()
                return {s: "fail:login" for s in symbols}
        except Exception as exc:
            log.error("Login error: %s", exc)
            browser.close()
            return {s: "fail:login_error" for s in symbols}

        log.info("Logged in. Downloading %d symbols...", len(symbols))

        for sym in symbols:
            out_path = output_dir / f"{sym}.xlsx"
            if out_path.exists():
                results[sym] = "skip"
                continue

            # Try consolidated first, then standalone
            downloaded = False
            for suffix in ("consolidated", ""):
                url = f"https://www.screener.in/company/{sym}/{suffix}/"
                try:
                    page.goto(url, timeout=20000)
                    time.sleep(1.5)  # let JS render

                    # Check 404
                    if (page.locator("h1:has-text('Page not found')").count() > 0 or
                            page.locator("text=No company found").count() > 0):
                        continue

                    # Find export button
                    export = page.locator(
                        "a:has-text('Export to Excel'), "
                        "a[href*='export'], "
                        "button:has-text('Export')"
                    ).first
                    if export.count() == 0:
                        continue

                    with page.expect_download(timeout=30000) as dl_info:
                        export.click()
                    dl = dl_info.value
                    dl.save_as(str(out_path))
                    size_kb = out_path.stat().st_size // 1024
                    log.info("  ✅ %s — %d KB", sym, size_kb)
                    results[sym] = "ok"
                    downloaded = True
                    break

                except PWTimeout:
                    log.warning("  ⏱ %s — timeout on %s", sym, suffix or "standalone")
                    continue
                except Exception as exc:
                    log.warning("  ❌ %s — %s", sym, exc)
                    results[sym] = f"fail:{type(exc).__name__}"
                    downloaded = True  # don't retry other suffix
                    break

            if not downloaded and sym not in results:
                results[sym] = "fail:not_found"
                log.warning("  ❌ %s — not found on screener", sym)

            # Human-like delay between downloads
            delay = random.uniform(MIN_DELAY, MAX_DELAY)
            log.debug("  Waiting %.1fs...", delay)
            time.sleep(delay)

        browser.close()

    return results


def run_batch(args) -> None:
    load_env()
    email    = os.environ.get("SCREENER_EMAIL", "")
    password = os.environ.get("SCREENER_PASSWORD", "")

    if not email or not password:
        print("\nERROR: Set SCREENER_EMAIL and SCREENER_PASSWORD in .env\n")
        sys.exit(1)

    output_dir = get_output_dir()
    state = load_state(output_dir)

    if args.reset:
        state = {
            "started_at": datetime.now().isoformat(),
            "completed": [], "failed": {}, "skipped": [],
            "total_downloads": 0, "last_run": None,
        }
        save_state(output_dir, state)
        print("State reset. Starting fresh.")

    pending = pending_symbols(state, output_dir)

    if not pending:
        print("\n✅ All symbols already downloaded!")
        print_progress(state, output_dir)
        return

    # Pick batch
    batch_size = BATCH_SIZE + random.randint(0, BATCH_JITTER)
    batch = pending[:batch_size]

    print(f"\n{'='*55}")
    print(f"  Screener Batch Download — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"  Batch: {', '.join(batch)}")
    print(f"  Remaining after this: {len(pending) - len(batch)}")
    print(f"{'='*55}\n")

    results = download_batch(batch, output_dir, email, password)

    # Update state
    for sym, status in results.items():
        if status == "ok":
            if sym not in state["completed"]:
                state["completed"].append(sym)
            state["failed"].pop(sym, None)
            state["total_downloads"] += 1
        elif status == "skip":
            if sym not in state["completed"]:
                state["completed"].append(sym)
        elif status == "fail:not_found":
            state["skipped"].append(sym)
        elif status.startswith("fail"):
            state["failed"][sym] = {"reason": status, "at": datetime.now().isoformat()}

    save_state(output_dir, state)
    print_progress(state, output_dir)

    # Queue ingestion jobs if Pi stack is running
    _queue_ingestion_jobs(batch, [s for s, v in results.items() if v == "ok"])


def run_continuous(args) -> None:
    """Run forever, doing one batch per hour."""
    load_env()
    output_dir = get_output_dir()

    print(f"""
╔══════════════════════════════════════════════════════╗
║   Screener Continuous Downloader                     ║
║   {BATCH_SIZE}-{BATCH_SIZE+BATCH_JITTER} downloads per hour, every hour          ║
║   Press Ctrl+C to stop (progress is saved)           ║
╚══════════════════════════════════════════════════════╝
""")

    while True:
        state = load_state(output_dir)
        pending = pending_symbols(state, output_dir)

        if not pending:
            print("\n✅ All symbols downloaded! Nothing left to do.")
            print_progress(state, output_dir)
            break

        # Run one batch
        run_batch(args)

        # Wait until next hour slot
        next_run = datetime.now() + timedelta(minutes=60)
        print(f"\n  Next batch at: {next_run.strftime('%H:%M:%S')}")
        print("  (sleeping 60 minutes — Ctrl+C to stop)\n")

        try:
            time.sleep(3600)
        except KeyboardInterrupt:
            print("\n\nStopped. Progress saved. Run again to continue.")
            break


def _queue_ingestion_jobs(batch: list[str], downloaded: list[str]) -> None:
    """Tell the Pi to re-ingest fundamentals for downloaded symbols."""
    if not downloaded:
        return
    repo = Path(__file__).resolve().parent.parent
    try:
        import subprocess
        result = subprocess.run(
            ["docker", "compose", "-f", str(repo / "docker-compose.pi.yml"),
             "--env-file", str(repo / ".env"), "exec", "-T", "backend",
             "python3", "-c", f"""
import sys; sys.path.insert(0, '/app')
from database.session import make_engine, session_factory
from backend.services.jobs import enqueue
from sqlalchemy import text
engine = make_engine()
S = session_factory(engine)
syms = {downloaded!r}
with S() as s:
    n = 0
    for sym in syms:
        iid = s.execute(text("SELECT id FROM instruments WHERE symbol=:s AND exchange='NSE'"), {{"s": sym}}).scalar()
        if iid and enqueue(s, 'financial_result_sync', entity_id=iid, priority=200, dedupe_key=f'screener:{{iid}}'):
            n += 1
    s.commit()
    print(f'Queued {{n}} ingestion jobs')
"""],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            log.info("Ingestion: %s", result.stdout.strip())
    except Exception:
        pass  # Pi stack may not be running — that's fine, files will be picked up on next restart


def main():
    parser = argparse.ArgumentParser(description="Screener.in scheduled downloader")
    parser.add_argument("--batch-only",  action="store_true",
                        help="Download one batch and exit (for cron)")
    parser.add_argument("--reset",       action="store_true",
                        help="Reset progress and start over")
    parser.add_argument("--status",      action="store_true",
                        help="Show progress and exit")
    parser.add_argument("--symbols",     default="",
                        help="Override: comma-separated symbols to download now")
    args = parser.parse_args()

    load_env()
    output_dir = get_output_dir()

    if args.status:
        state = load_state(output_dir)
        print_progress(state, output_dir)
        return

    if args.symbols:
        # Override symbol list for this run
        global ALL_SYMBOLS
        ALL_SYMBOLS = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    if args.batch_only or args.reset:
        run_batch(args)
    else:
        run_continuous(args)


if __name__ == "__main__":
    main()
