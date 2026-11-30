#!/usr/bin/env bash
# Validates NVIDIA driver / container GPU access on a Linux tower.
set -uo pipefail
ok(){ echo "[ok]   $*"; }; bad(){ echo "[FAIL] $*"; fail=1; }; fail=0
command -v nvidia-smi >/dev/null || { bad "nvidia-smi not found: install the NVIDIA driver (>= 535)"; exit 1; }
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader || bad "nvidia-smi failed"
mem=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1)
[ "${mem:-0}" -ge 8000 ] && ok "VRAM ${mem} MiB" || bad "VRAM ${mem} MiB (< 8 GiB: large local LLMs will not fit)"
if command -v docker >/dev/null; then
  docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi -L >/dev/null 2>&1 \
    && ok "Docker can access the GPU" || bad "Docker cannot see the GPU: install nvidia-container-toolkit and 'sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker'"
else bad "docker not installed"; fi
exit $fail
