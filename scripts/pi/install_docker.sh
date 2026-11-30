#!/usr/bin/env bash
# Installs Docker Engine + compose plugin from the official Docker apt repository (Debian bookworm, arm64).
. "$(dirname "$0")/lib.sh"
[ "$(id -u)" -ne 0 ] || die "Run as a normal user (sudo is invoked internally)."
if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then info "Docker already installed: $(docker --version)"; exit 0; fi
. /etc/os-release
[ "${ID:-}" = "debian" ] || [ "${ID:-}" = "raspbian" ] || die "Expected Raspberry Pi OS (Debian). Found ${ID:-unknown}."

sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg | sudo gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg
echo "deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo usermod -aG docker "$(id -un)"

# Keep container logs small on the SD card, and make Docker wait for the USB HDD at boot.
sudo mkdir -p /etc/docker /etc/systemd/system/docker.service.d
echo '{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"3"}}' | sudo tee /etc/docker/daemon.json >/dev/null
printf '[Unit]\nRequiresMountsFor=%s\n' "$DATA_ROOT" | sudo tee /etc/systemd/system/docker.service.d/10-stockdata-mount.conf >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now docker
info "Docker installed. LOG OUT AND BACK IN (docker group), then continue with scripts/pi/configure_storage.sh"
