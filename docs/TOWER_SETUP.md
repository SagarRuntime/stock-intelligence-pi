# PC ↔ Raspberry Pi Communication

## Architecture

```
┌─────────────────────────────────────────────────────┐
│  Raspberry Pi 4 (always on, LAN IP e.g. 192.168.1.10)│
│                                                       │
│  PostgreSQL ← FastAPI (port 8000) ← Streamlit (8501) │
│                    ↑                                  │
│              Pi Worker (job queue)                    │
└─────────────────────────────────────────────────────┘
         ↑  outbound HTTPS polling only
         │  (Pi never initiates to Tower)
┌─────────────────────────────────────────────────────┐
│  Tower PC (Windows/Linux, optional, GPU)             │
│                                                       │
│  Tower Worker → polls Pi API → claims heavy jobs     │
│               → saves results back to Pi DB via API  │
└─────────────────────────────────────────────────────┘
```

**Key principle:** The Tower always calls the Pi. The Pi never calls the Tower.
If the Tower is off, the Pi continues normally. Heavy jobs just wait in the queue.

---

## Step 1 — Pi is the server

After running `deploy_rpi.sh`, the Pi exposes:
- Dashboard: `http://<PI_LAN_IP>:8501`
- API:       `http://<PI_LAN_IP>:8000`

Find the Pi's LAN IP:
```bash
# On the Pi
hostname -I | awk '{print $1}'
# e.g. 192.168.1.10
```

---

## Step 2 — Create a Tower worker token on the Pi

```bash
# On the Pi (or from any browser logged in as admin)
curl -X POST "http://<PI_LAN_IP>:8000/api/auth/tokens?name=tower" \
  -H "Authorization: Bearer <your-admin-token>"
```

Or from the dashboard:
1. Open `http://<PI_LAN_IP>:8501`
2. Sign in as admin
3. Settings → (API tokens section — Phase 3 UI; for now use the curl command above)

**Save the token** — it is shown only once.

---

## Step 3 — Deploy Tower worker on Windows

```powershell
# In PowerShell on the Tower PC
cd C:\path\to\stock-intelligence-pi

.\scripts\tower\install_tower_windows.ps1 `
  -PiApiUrl "http://192.168.1.10:8000" `
  -WorkerToken "sip_xxxxxxxxxxxx"
```

This will:
- Validate Docker Desktop + NVIDIA GPU
- Write `.env.tower` (token stored locally, mode 600)
- Start the tower worker container
- Register a Windows Scheduled Task to start it at boot

---

## Step 4 — Deploy Tower worker on Linux

```bash
cd ~/stock-intelligence-pi

SIP_PI_API_URL=http://192.168.1.10:8000 \
SIP_WORKER_API_TOKEN=sip_xxxxxxxxxxxx \
./scripts/tower/install_tower_linux.sh
```

---

## Step 5 — Verify the connection

**On the Pi dashboard** → System Health page → Workers section.
You should see the tower worker listed as **online**.

**On the Tower:**
```bash
# Linux
./scripts/tower/worker_health.sh

# Windows PowerShell
.\scripts\tower\worker_health.ps1
```

Expected output:
```
container: running
Pi API: reachable
```

---

## Accessing the Pi dashboard from your PC

### Same WiFi / LAN (simplest)
Just open `http://<PI_LAN_IP>:8501` in any browser on the same network.

### From outside the LAN (Tailscale — recommended)

1. **Install Tailscale on the Pi:**
```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
# Note the Tailscale IP shown (e.g. 100.64.x.x)
```

2. **Install Tailscale on your PC/Mac/phone:**
   Download from https://tailscale.com/download

3. **Update Pi .env to use the Tailscale IP:**
```bash
# On the Pi
nano ~/stock-intelligence-pi/.env
# Change SIP_BIND_ADDR=<tailscale-ip>
# Change SIP_DASHBOARD_URL=http://<tailscale-ip>:8501
docker compose -f docker-compose.pi.yml --env-file .env up -d
```

4. **Access from anywhere:**
   `http://100.64.x.x:8501`

### Port forwarding (NOT recommended)
Do not expose ports 8000 or 8501 directly to the Internet.
The dashboard uses plain HTTP. Use Tailscale instead.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| Can't reach Pi from PC | Check `SIP_BIND_ADDR` in `.env` — must be the Pi's LAN IP, not `127.0.0.1` |
| Tower shows OFFLINE on dashboard | Check tower container is running: `docker compose -f docker-compose.tower.yml ps` |
| Tower can't reach Pi | Ping the Pi from the Tower. Check Windows Firewall allows port 8000 inbound on the Pi (if Pi is Windows) |
| Pi IP changes after reboot | Set a static IP on your router (DHCP reservation by MAC address) |
| Dashboard slow on Pi | Normal — Pi 4 is not a fast server. Use the scanner filters to limit results |
| PostgreSQL won't start | Check HDD is mounted: `mountpoint /mnt/stockdata` |
| Docker group error | Log out and back in after `deploy_rpi.sh`, or run `newgrp docker` |

---

## Network diagram (home setup)

```
Internet
    │
    │ (no ports forwarded)
┌───┴────────────────────────────────────────────┐
│  Home Router (192.168.1.1)                      │
│  DHCP reservation: Pi → 192.168.1.10            │
└───┬──────────────┬──────────────────────────────┘
    │              │
    │              │ WiFi / Ethernet
    │         ┌────┴──────────────────┐
    │         │  Raspberry Pi 4       │
    │         │  192.168.1.10         │
    │         │  :8000 API            │
    │         │  :8501 Dashboard      │
    │         └───────────────────────┘
    │
    │ Ethernet
┌───┴──────────────────────────────────────────┐
│  Tower PC (Windows/Linux)                     │
│  192.168.1.20                                 │
│  Tower worker → polls http://192.168.1.10:8000│
└──────────────────────────────────────────────┘

Your phone/laptop → http://192.168.1.10:8501 (same WiFi)
Remote access     → Tailscale (no port forwarding needed)
```
