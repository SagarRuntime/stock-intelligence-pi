"""Health checks: storage (HDD mount guard), database, disk space/inodes, temperature, workers, providers."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from common.config import Settings


def storage_check(settings: Settings) -> dict[str, Any]:
    root = settings.data_root
    res: dict[str, Any] = {"component": "storage", "path": str(root)}
    if not root.exists():
        return {**res, "status": "FAIL", "detail": "data root missing (USB HDD not mounted?)"}
    if settings.require_storage_marker and not settings.marker_path.exists():
        return {**res, "status": "FAIL",
                "detail": f"marker {settings.storage_marker_name} missing - the HDD is not mounted; refusing to treat the SD card as data storage"}
    try:
        probe = root / ".write_probe"
        probe.write_text("ok")
        probe.unlink()
    except OSError as exc:
        return {**res, "status": "FAIL", "detail": f"not writable: {exc}"}
    du = shutil.disk_usage(root)
    free_gb = du.free / 1e9
    st = os.statvfs(root)
    inode_free_pct = (st.f_favail / st.f_files * 100.0) if st.f_files else 100.0
    status, detail = "OK", "mounted and writable"
    if free_gb < settings.min_free_gb:
        status, detail = "WARN", f"low free space {free_gb:.1f} GB"
    if inode_free_pct < settings.min_free_inode_pct:
        status, detail = "WARN", f"low free inodes {inode_free_pct:.1f}%"
    return {**res, "status": status, "detail": detail, "free_gb": round(free_gb, 1),
            "total_gb": round(du.total / 1e9, 1), "used_pct": round((du.used / du.total) * 100, 1),
            "inode_free_pct": round(inode_free_pct, 1)}


def temperature_check() -> dict[str, Any]:
    p = Path("/sys/class/thermal/thermal_zone0/temp")
    if not p.exists():
        return {"component": "pi_temperature", "status": "OK", "detail": "not available on this host"}
    c = int(p.read_text().strip()) / 1000.0
    status = "FAIL" if c >= 80 else "WARN" if c >= 70 else "OK"
    return {"component": "pi_temperature", "status": status, "temp_c": round(c, 1),
            "detail": "throttling starts near 80C" if status != "OK" else "normal"}


def db_check(s: Session) -> dict[str, Any]:
    try:
        v = s.execute(text("SELECT 1")).scalar()
        size = s.execute(text("SELECT pg_database_size(current_database())")).scalar()
        return {"component": "database", "status": "OK" if v == 1 else "FAIL", "size_mb": round(size / 1e6, 1)}
    except Exception as exc:
        return {"component": "database", "status": "FAIL", "detail": str(exc)[:200]}


def workers_check(s: Session) -> list[dict[str, Any]]:
    rows = s.execute(text(
        "SELECT worker_id, kind, host, last_seen, current_job_id, capabilities, "
        "EXTRACT(EPOCH FROM (now() - last_seen)) AS age_s FROM worker_heartbeats ORDER BY kind, worker_id")).mappings().all()
    out = []
    for r in rows:
        out.append({**dict(r), "status": "OK" if r["age_s"] < 90 else "OFFLINE"})
    return out


def backup_check(s: Session) -> dict[str, Any]:
    r = s.execute(text("SELECT kind, created_at, verified, EXTRACT(EPOCH FROM (now()-created_at))/3600 AS age_h "
                       "FROM backup_records ORDER BY created_at DESC LIMIT 1")).mappings().first()
    if not r:
        return {"component": "backup", "status": "WARN", "detail": "no backup recorded yet"}
    status = "OK" if r["verified"] and r["age_h"] < 36 else "WARN"
    return {"component": "backup", "status": status, "last": r["created_at"].isoformat(),
            "verified": r["verified"], "age_hours": round(float(r["age_h"]), 1)}


def full_report(s: Session, settings: Settings) -> dict[str, Any]:
    comps = [storage_check(settings), db_check(s), temperature_check(), backup_check(s)]
    prov = s.execute(text("SELECT provider, status, is_demo, last_success_at, last_error, consecutive_failures "
                          "FROM provider_state")).mappings().all()
    workers = workers_check(s)
    worst = "OK"
    for c in comps:
        if c["status"] == "FAIL":
            worst = "FAIL"
        elif c["status"] == "WARN" and worst != "FAIL":
            worst = "WARN"
    return {"overall": worst, "components": comps, "providers": [dict(p) for p in prov], "workers": workers,
            "demo_mode": settings.demo_mode}
