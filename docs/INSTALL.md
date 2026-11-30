# Installation (Raspberry Pi OS Lite 64-bit)

1. Flash Raspberry Pi OS Lite (64-bit, Bookworm), enable SSH, set hostname `raspberrypi` (or your own), `sudo apt update && sudo apt full-upgrade -y && sudo apt install -y git curl rsync smartmontools`.
2. Connect the HDD (see `STORAGE.md` warnings). `git clone <repo> && cd stock-intelligence-pi`.
3. `scripts/pi/check_prerequisites.sh` -> fix what it reports (`scripts/pi/install_docker.sh`, then log out/in).
4. `scripts/pi/prepare_usb_hdd.sh` (list) -> `scripts/pi/prepare_usb_hdd.sh /dev/sdX` (type the exact confirmation) -> note the printed UUID -> `scripts/pi/configure_storage.sh <UUID>`. Reboot once and confirm `mountpoint /mnt/stockdata`.
5. `cp .env.example .env`; set `SIP_BIND_ADDR=<Pi LAN IP>`, `SIP_DASHBOARD_URL`, `SIP_PI_RAM_PROFILE` (4gb|8gb); optional Telegram: create a bot with @BotFather, put `SIP_TELEGRAM_BOT_TOKEN` and your numeric `SIP_TELEGRAM_CHAT_ID` (message the bot once first). Leave `CHANGE_ME` values: deploy fills them with random secrets.
6. `scripts/pi/deploy_pi.sh` - prints the generated admin password once. First build on a Pi takes several minutes.
7. Open `http://<pi-ip>:8501`. Demo mode shows a banner; initial demo ingestion finishes in minutes (real providers: ~48 h at 3 req/s, progress/ETA on Home).
8. Verify: `scripts/pi/health_check.sh`; `docker compose -f docker-compose.pi.yml ps`; run `scripts/backup/backup_database.sh daily` once and confirm "backup verified".

Add watchlist: Settings -> Watchlist (admin). Tower: `scripts/tower/install_tower_linux.sh` / `install_tower_windows.ps1` (needs a worker token: `POST /api/auth/tokens?name=tower` as admin). Phase 1 tower worker only registers/heartbeats and reports the GPU.
