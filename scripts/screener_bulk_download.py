#!/usr/bin/env python3
"""
scripts/screener_bulk_download.py
==================================
One-time / monthly script to download Screener.in Excel exports
for ALL stocks in your watchlist + Nifty 500.

Usage:
    python3 scripts/screener_bulk_download.py \
        --email your@email.com \
        --password yourpassword \
        --output /mnt/stockdata/market-data/screener \
        --symbols RELIANCE,TCS,HDFCBANK   # optional: override symbol list

    # Or use environment variables:
    SCREENER_EMAIL=x SCREENER_PASSWORD=y python3 scripts/screener_bulk_download.py

What it does:
    1. Logs into screener.in with your credentials
    2. Downloads the Excel export for each symbol
    3. Saves as {SYMBOL}.xlsx in the output directory
    4. Skips already-downloaded files (unless --force)
    5. Respects rate limits (2 sec between downloads)
    6. Prints a summary at the end

Requirements:
    pip install playwright openpyxl requests
    playwright install chromium

Screener.in free account:
    - Sign up at screener.in (free)
    - Excel export is available on the free tier for individual companies
    - No API key needed — just your login credentials

Notes:
    - Run once a month after quarterly results season (Jan, Apr, Jul, Oct)
    - Takes ~2-3 hours for 500 stocks (rate limited to be respectful)
    - Use --symbols to download only specific stocks
    - The Pi reads these files automatically from SIP_SCREENER_DIR
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("screener_bulk")

# ── Nifty 500 symbols (NSE) ───────────────────────────────────────────────────
# This is the full Nifty 500 list as of 2024. Update annually from:
# https://www.nseindia.com/market-data/live-equity-market?symbol=NIFTY%20500
NIFTY_500 = [
    # Nifty 50
    "RELIANCE","TCS","HDFCBANK","INFY","ICICIBANK","HINDUNILVR","ITC","SBIN",
    "BHARTIARTL","KOTAKBANK","LT","AXISBANK","ASIANPAINT","MARUTI","SUNPHARMA",
    "TITAN","BAJFINANCE","WIPRO","ULTRACEMCO","NESTLEIND","POWERGRID","NTPC",
    "TECHM","HCLTECH","TATAMOTORS","TATASTEEL","JSWSTEEL","ONGC","COALINDIA",
    "BAJAJFINSV","ADANIENT","ADANIPORTS","GRASIM","DIVISLAB","DRREDDY",
    "CIPLA","EICHERMOT","HEROMOTOCO","BPCL","BRITANNIA","APOLLOHOSP",
    "TATACONSUM","HINDALCO","INDUSINDBK","SBILIFE","HDFCLIFE","LTI","M&M",
    "VEDL","UPL",
    # Nifty Next 50
    "DMART","PIDILITIND","BANKBARODA","GAIL","HAL","DABUR","SIEMENS","HAVELLS",
    "MUTHOOTFIN","CHOLAFIN","TORNTPHARM","BERGEPAINT","COLPAL","MARICO",
    "GODREJCP","AMBUJACEM","SHREECEM","INDIGO","TRENT","NAUKRI","ZOMATO",
    "PAYTM","POLICYBZR","DELHIVERY","NYKAA","IRCTC","CONCOR","RECLTD",
    "PFC","NHPC","SJVN","IRFC","RVNL","RAILTEL","HUDCO","NBCC","BHEL",
    "SAIL","NMDC","MOIL","NALCO","HINDCOPPER","KIOCL","GMRINFRA","ADANIGREEN",
    "ADANITRANS","ADANIPOWER","TATAPOWER","TORNTPOWER","CESC",
    # Nifty 200 additions
    "MPHASIS","ASHOKLEY","FEDERALBNK","KPITTECH","TRIDENT","PERSISTENT",
    "COFORGE","LTTS","MINDTREE","MFSL","MAXHEALTH","FORTIS","METROPOLIS",
    "LALPATHLAB","THYROCARE","KRBL","AVANTIFEED","ZYDUSLIFE","ALKEM",
    "AUROPHARMA","BIOCON","GLENMARK","IPCALAB","LUPIN","NATCOPHARM",
    "PFIZER","SANOFI","ABBOTINDIA","GLAXO","AJANTPHARM","GRANULES",
    "LAURUSLABS","SOLARA","SUVEN","SEQUENT","JUBLPHARMA","ERIS","CAPLIPOINT",
    "INDIAMART","JUSTDIAL","INFOEDGE","MATRIMONY","CARTRADE","EASEMYTRIP",
    "RATEGAIN","LATENTVIEW","HAPPYMINDS","TANLA","MASTEK","ZENSAR",
    "HEXAWARE","NIIT","CYIENT","KFINTECH","CAMS","CDSL","BSE","MCX",
    # Nifty 500 additions
    "PAGEIND","WHIRLPOOL","VOLTAS","BLUESTARCO","SYMPHONY","CROMPTON",
    "ORIENTELEC","POLYCAB","FINOLEX","HAVELLS","VGUARD","BAJAJELEC",
    "AMBER","DIXON","KAYNES","SYRMA","IDEAFORGE","PARAS","ELGIEQUIP",
    "GRINDWELL","CARBORUNIV","CUMMINSIND","THERMAX","BHARAT","KIRLOSKAR",
    "GREENPANEL","CENTURYPLY","GREENPLY","ASTRAL","PRINCEPIPE","FINOLEX",
    "SUPREMEIND","NILKAMAL","MOLD-TEK","UFLEX","HUHTAMAKI","ESTER",
    "BALRAMCHIN","RENUKA","DHAMPUR","TRIVENI","EID","BAJAJHIND","DCMSHRIRAM",
    "GNFC","DEEPAKNTR","AARTI","VINATI","NAVINFLUOR","SRF","ATUL","PIDILITIND",
    "BASF","AKZOINDIA","KANSAINER","BERGER","INDIGO","SPICEJET","BLUEDART",
    "GATI","MAHLOG","TCI","ALLCARGO","GATEWAY","CONCOR","AEGISLOG",
    "MAHINDCIE","ENDURANCE","SUPRAJIT","MINDA","MOTHERSON","BOSCHLTD",
    "EXIDEIND","AMARAJABAT","CEATLTD","APOLLOTYRE","MRF","BALKRISIND",
    "TVSSRICHAK","GABRIEL","JAMNA","SUBROS","UCALFUEL","SUNDRMFAST",
    "SCHAEFFLER","SKF","TIMKEN","NRB","GREAVESCOT","ESCORTS","VSTTILLERS",
    "FORCEMOT","SMLISUZU","TIINDIA","WABCOINDIA","SUNDARAM","SHRIRAMFIN",
    "BAJAJFINSV","MUTHOOTFIN","MANAPPURAM","IIFL","PNBHOUSING","CANFINHOME",
    "LICHSGFIN","GRUH","REPCO","APTUS","HOMEFIRST","AAVAS","CREDITACC",
    "SPANDANA","ARMAN","UJJIVAN","EQUITAS","SURYODAY","ESAFSFB","UTKARSH",
    "IDFC","IDFCFIRSTB","RBLBANK","DCBBANK","KTKBANK","CSBBANK","SOUTHBANK",
    "LAKSHVILAS","UJJIVANSFB","BANDHANBNK","AUBANK","FINOPB","JKBANK",
]

# Remove duplicates while preserving order
NIFTY_500 = list(dict.fromkeys(NIFTY_500))


def parse_args():
    p = argparse.ArgumentParser(description="Bulk download Screener.in Excel exports")
    p.add_argument("--email",    default=os.environ.get("SCREENER_EMAIL", ""))
    p.add_argument("--password", default=os.environ.get("SCREENER_PASSWORD", ""))
    p.add_argument("--output",   default=os.environ.get("SIP_SCREENER_DIR",
                                  "/mnt/stockdata/market-data/screener"))
    p.add_argument("--symbols",  default="", help="Comma-separated list (default: Nifty 500)")
    p.add_argument("--force",    action="store_true", help="Re-download even if file exists")
    p.add_argument("--delay",    type=float, default=2.5, help="Seconds between downloads")
    p.add_argument("--limit",    type=int,   default=0,   help="Max symbols to download (0=all)")
    p.add_argument("--dry-run",  action="store_true", help="List what would be downloaded, don't download")
    p.add_argument("--no-browser", action="store_true", help="Use requests instead of Playwright (less reliable)")
    return p.parse_args()


# ── Playwright-based downloader (recommended) ─────────────────────────────────
def download_with_playwright(symbols: list[str], output_dir: Path, email: str,
                              password: str, force: bool, delay: float,
                              dry_run: bool) -> dict[str, str]:
    try:
        from playwright.sync_api import TimeoutError as PWTimeout
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.error("Playwright not installed. Run: pip install playwright && playwright install chromium")
        sys.exit(1)

    results: dict[str, str] = {}  # symbol -> "ok" | "skip" | "fail:<reason>"

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            accept_downloads=True,
        )
        page = ctx.new_page()

        # ── Login ──────────────────────────────────────────────────────────────
        log.info("Logging into screener.in ...")
        page.goto("https://www.screener.in/login/", timeout=30000)
        page.fill('input[name="username"]', email)
        page.fill('input[name="password"]', password)
        page.click('button[type="submit"]')
        try:
            page.wait_for_url("**/dash/**", timeout=15000)
            log.info("Login successful")
        except PWTimeout:
            # Some accounts redirect to / after login
            if "login" in page.url:
                log.error("Login failed — check your email/password")
                browser.close()
                sys.exit(1)
            log.info("Login successful (redirected to %s)", page.url)

        # ── Download loop ──────────────────────────────────────────────────────
        for i, sym in enumerate(symbols, 1):
            out_path = output_dir / f"{sym}.xlsx"
            if out_path.exists() and not force:
                log.info("[%d/%d] %s — skip (already exists)", i, len(symbols), sym)
                results[sym] = "skip"
                continue

            if dry_run:
                log.info("[%d/%d] %s — would download", i, len(symbols), sym)
                results[sym] = "dry-run"
                continue

            url = f"https://www.screener.in/company/{sym}/consolidated/"
            log.info("[%d/%d] %s — fetching %s", i, len(symbols), sym, url)

            try:
                page.goto(url, timeout=20000)
                # Check if company exists
                if page.locator("h1:has-text('Page not found')").count() > 0:
                    # Try standalone
                    page.goto(f"https://www.screener.in/company/{sym}/", timeout=20000)
                if page.locator("h1:has-text('Page not found')").count() > 0:
                    log.warning("[%d/%d] %s — not found on screener", i, len(symbols), sym)
                    results[sym] = "fail:not_found"
                    time.sleep(delay)
                    continue

                # Find the Export to Excel button/link
                export_link = page.locator("a:has-text('Export to Excel'), a[href*='export/']").first
                if export_link.count() == 0:
                    log.warning("[%d/%d] %s — no export button found", i, len(symbols), sym)
                    results[sym] = "fail:no_export_button"
                    time.sleep(delay)
                    continue

                # Click and wait for download
                with page.expect_download(timeout=30000) as dl_info:
                    export_link.click()
                download = dl_info.value
                download.save_as(str(out_path))
                size_kb = out_path.stat().st_size // 1024
                log.info("[%d/%d] %s — saved %s (%d KB)", i, len(symbols), sym, out_path.name, size_kb)
                results[sym] = "ok"

            except PWTimeout:
                log.warning("[%d/%d] %s — timeout", i, len(symbols), sym)
                results[sym] = "fail:timeout"
            except Exception as exc:
                log.warning("[%d/%d] %s — error: %s", i, len(symbols), sym, exc)
                results[sym] = f"fail:{type(exc).__name__}"

            time.sleep(delay)

        browser.close()

    return results


# ── Requests-based downloader (fallback, less reliable) ───────────────────────
def download_with_requests(symbols: list[str], output_dir: Path, email: str,
                            password: str, force: bool, delay: float,
                            dry_run: bool) -> dict[str, str]:
    try:
        import requests
    except ImportError:
        log.error("requests not installed: pip install requests")
        sys.exit(1)

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.screener.in/",
    })

    # Get CSRF token
    r = session.get("https://www.screener.in/login/", timeout=15)
    import re
    csrf = re.search(r'csrfmiddlewaretoken.*?value="([^"]+)"', r.text)
    if not csrf:
        log.error("Could not get CSRF token from screener.in")
        sys.exit(1)

    # Login
    r = session.post("https://www.screener.in/login/", data={
        "csrfmiddlewaretoken": csrf.group(1),
        "username": email,
        "password": password,
        "next": "/dash/",
    }, headers={"Referer": "https://www.screener.in/login/"}, timeout=15)

    if "login" in r.url or r.status_code != 200:
        log.error("Login failed — check credentials")
        sys.exit(1)
    log.info("Login successful")

    results: dict[str, str] = {}
    for i, sym in enumerate(symbols, 1):
        out_path = output_dir / f"{sym}.xlsx"
        if out_path.exists() and not force:
            log.info("[%d/%d] %s — skip", i, len(symbols), sym)
            results[sym] = "skip"
            continue
        if dry_run:
            results[sym] = "dry-run"
            continue

        # Try consolidated first, then standalone
        for suffix in ("consolidated", ""):
            url = f"https://www.screener.in/company/{sym}/{suffix}/"
            try:
                page_r = session.get(url, timeout=15)
                if page_r.status_code == 404:
                    continue
                # Find export URL
                m = re.search(r'href="(/api/company/[^"]+/export/[^"]*)"', page_r.text)
                if not m:
                    m = re.search(r'href="([^"]+export[^"]*\.xlsx[^"]*)"', page_r.text)
                if not m:
                    continue
                export_url = "https://www.screener.in" + m.group(1) if m.group(1).startswith("/") else m.group(1)
                dl = session.get(export_url, timeout=30)
                if dl.status_code == 200 and len(dl.content) > 1000:
                    out_path.write_bytes(dl.content)
                    log.info("[%d/%d] %s — saved %d KB", i, len(symbols), sym, len(dl.content)//1024)
                    results[sym] = "ok"
                    break
            except Exception as exc:
                log.warning("[%d/%d] %s — %s", i, len(symbols), sym, exc)
                results[sym] = f"fail:{type(exc).__name__}"
                break
        else:
            if sym not in results:
                results[sym] = "fail:not_found"
        time.sleep(delay)

    return results


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    args = parse_args()

    if not args.email or not args.password:
        print("""
ERROR: Screener.in credentials required.

Set them as environment variables:
    export SCREENER_EMAIL=your@email.com
    export SCREENER_PASSWORD=yourpassword
    python3 scripts/screener_bulk_download.py

Or pass as arguments:
    python3 scripts/screener_bulk_download.py --email x@y.com --password abc

Sign up free at: https://www.screener.in/register/
""")
        sys.exit(1)

    # Symbol list
    if args.symbols:
        symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        symbols = list(NIFTY_500)

    if args.limit:
        symbols = symbols[:args.limit]

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Check what's already downloaded
    existing = {p.stem for p in output_dir.glob("*.xlsx")}
    pending = [s for s in symbols if s not in existing] if not args.force else symbols

    print(f"""
╔══════════════════════════════════════════════════════════╗
║         Screener.in Bulk Download                        ║
╠══════════════════════════════════════════════════════════╣
║  Total symbols    : {len(symbols):<38}║
║  Already have     : {len(existing):<38}║
║  To download      : {len(pending):<38}║
║  Output directory : {str(output_dir)[:38]:<38}║
║  Delay between    : {args.delay}s{'':<35}║
║  Estimated time   : {_eta(len(pending), args.delay):<38}║
╚══════════════════════════════════════════════════════════╝
""")

    if args.dry_run:
        print("DRY RUN — symbols that would be downloaded:")
        for s in pending:
            print(f"  {s}")
        sys.exit(0)

    if not pending:
        print("Nothing to download. Use --force to re-download all.")
        sys.exit(0)

    # Download
    start = datetime.now()
    if args.no_browser:
        results = download_with_requests(pending, output_dir, args.email,
                                          args.password, args.force, args.delay, args.dry_run)
    else:
        results = download_with_playwright(pending, output_dir, args.email,
                                            args.password, args.force, args.delay, args.dry_run)

    # Summary
    ok    = sum(1 for v in results.values() if v == "ok")
    skip  = sum(1 for v in results.values() if v == "skip")
    fail  = {k: v for k, v in results.items() if v.startswith("fail")}
    elapsed = (datetime.now() - start).seconds

    print(f"""
╔══════════════════════════════════════════════════════════╗
║  SUMMARY                                                 ║
╠══════════════════════════════════════════════════════════╣
║  Downloaded  : {ok:<42}║
║  Skipped     : {skip:<42}║
║  Failed      : {len(fail):<42}║
║  Time taken  : {elapsed}s{'':<39}║
╚══════════════════════════════════════════════════════════╝
""")

    if fail:
        print("Failed symbols:")
        for sym, reason in fail.items():
            print(f"  {sym:20} {reason}")

    # Save manifest
    manifest = {
        "downloaded_at": datetime.now().isoformat(),
        "total": len(symbols),
        "ok": ok,
        "skipped": skip,
        "failed": len(fail),
        "failed_symbols": fail,
        "output_dir": str(output_dir),
    }
    manifest_path = output_dir / "download_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2))
    print(f"Manifest saved: {manifest_path}")
    print(f"\nNext step: make sure SIP_SCREENER_DIR={output_dir} is in your .env")
    print("The Pi reads these files automatically — no restart needed.")


def _eta(n: int, delay: float) -> str:
    secs = n * (delay + 3)  # ~3s per page load
    if secs < 60:
        return f"~{int(secs)}s"
    if secs < 3600:
        return f"~{int(secs/60)} minutes"
    return f"~{secs/3600:.1f} hours"


if __name__ == "__main__":
    main()
