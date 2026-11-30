"""Tower worker (Phase 1 skeleton): registers with the Pi, reports CPU/GPU capability, and heartbeats.

It only makes OUTBOUND requests to the Pi API; if the Pi (or the tower's network) is down it keeps
retrying with backoff and never crashes. Heavy-job claiming (PDF/OCR/LLM/embeddings) is Phase 3 and will
use the same JobRunner semantics (lease, renew, release-on-shutdown) over the API.
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import socket
import subprocess
import threading

import httpx

from common.logging import configure_logging

log = logging.getLogger("sip.tower")
VERSION = "0.1.0-skeleton"


def detect_capabilities() -> dict:
    caps: dict = {"gpu": False, "cpu_count": os.cpu_count()}
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            out = subprocess.run([smi, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10, check=True).stdout.strip().splitlines()[0]
            name, mem, drv = [x.strip() for x in out.split(",")]
            caps.update(gpu=True, gpu_name=name, vram_mb=int(mem), driver=drv)
        except (subprocess.SubprocessError, ValueError, IndexError):
            log.warning("nvidia-smi present but failed; running CPU-only")
    return caps


def main() -> None:
    configure_logging(os.environ.get("SIP_LOG_LEVEL", "INFO"), "tower")
    base = os.environ["SIP_API_BASE_URL"].rstrip("/")
    token = os.environ["SIP_WORKER_API_TOKEN"]
    wid = f"tower-{os.environ.get('SIP_WORKER_NAME', socket.gethostname())}"
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    caps = detect_capabilities()
    log.info("tower worker starting", extra={"worker_id": wid, "caps": caps})
    failures = 0
    with httpx.Client(base_url=base, timeout=15.0, headers={"Authorization": f"Bearer {token}"}) as c:
        while not stop.is_set():
            try:
                r = c.post("/api/worker/heartbeat", json={"worker_id": wid, "kind": "tower", "host": socket.gethostname(),
                                                          "version": VERSION, "capabilities": caps})
                r.raise_for_status()
                failures = 0
                stop.wait(30)
            except httpx.HTTPError as exc:
                failures += 1
                delay = min(300, 5 * 2 ** min(failures, 6))
                log.warning("Pi unreachable (%s); retry in %ss", type(exc).__name__, delay)
                stop.wait(delay)
    log.info("tower worker stopped cleanly")


if __name__ == "__main__":
    main()
