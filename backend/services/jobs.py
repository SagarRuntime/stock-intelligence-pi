"""Database-backed job queue.

Guarantees
----------
* Atomic claim: ``SELECT ... FOR UPDATE SKIP LOCKED`` inside one UPDATE ... RETURNING statement, so two
  workers can never receive the same job and never block each other.
* Lease: a claimed job carries ``lease_expires_at``; running workers renew it. If a worker dies (tower
  powered off, Pi reboot) the lease expires and ``recover_expired`` returns the job to ``retry``.
* Fencing: every state change after the claim is conditional on ``worker_id`` matching. A worker that
  lost its lease (job reclaimed by another worker) cannot overwrite the new owner's result.
* Idempotent enqueue: partial unique index on ``dedupe_key`` for active jobs.
* Handlers must be idempotent (at-least-once delivery).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from common.timeutil import utcnow

ACTIVE = ("pending", "leased", "running", "retry")


def retry_delay_seconds(retry_count: int, base: float = 30.0, cap: float = 3600.0) -> float:
    """Exponential backoff: 30s, 60s, 120s ... capped at 1h."""
    return min(cap, base * (2 ** max(retry_count - 1, 0)))


def enqueue(
    s: Session,
    job_type: str,
    *,
    entity_id: int | None = None,
    priority: int = 100,
    queue: str = "pi",
    input_ref: dict[str, Any] | None = None,
    dedupe_key: str | None = None,
    max_retries: int = 5,
    available_at: datetime | None = None,
    algo_version: str | None = None,
) -> uuid.UUID | None:
    """Returns the new job id, or None if an identical active job already exists."""
    jid = uuid.uuid4()
    row = s.execute(
        text(
            """
            INSERT INTO jobs (id, job_type, queue, entity_id, priority, status, available_at, max_retries,
                              input_ref, dedupe_key, algo_version)
            VALUES (:id, :jt, :q, :eid, :prio, 'pending', COALESCE(:avail, now()), :mr,
                    CAST(:inp AS jsonb), :dk, :av)
            ON CONFLICT (dedupe_key) WHERE status IN ('pending','leased','running','retry') AND dedupe_key IS NOT NULL
            DO NOTHING
            RETURNING id
            """
        ),
        {"id": jid, "jt": job_type, "q": queue, "eid": entity_id, "prio": priority, "avail": available_at,
         "mr": max_retries, "inp": _json(input_ref), "dk": dedupe_key, "av": algo_version},
    ).first()
    return row[0] if row else None


def claim(
    s: Session,
    worker_id: str,
    *,
    queue: str = "pi",
    job_types: list[str] | None = None,
    lease_seconds: int = 120,
    limit: int = 1,
) -> list[dict[str, Any]]:
    """Atomically lease up to ``limit`` due jobs (lowest priority number first, then oldest)."""
    rows = s.execute(
        text(
            """
            UPDATE jobs SET status = 'leased', worker_id = :w,
                   lease_expires_at = now() + make_interval(secs => :lease)
            WHERE id IN (
                SELECT id FROM jobs
                WHERE status IN ('pending','retry') AND queue = :q AND available_at <= now()
                  AND (CAST(:types AS text[]) IS NULL OR job_type = ANY(CAST(:types AS text[])))
                ORDER BY priority, available_at, created_at
                LIMIT :lim
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id, job_type, entity_id, priority, retry_count, max_retries, input_ref, algo_version
            """
        ),
        {"w": worker_id, "q": queue, "lease": lease_seconds, "types": job_types, "lim": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def mark_running(s: Session, job_id: uuid.UUID, worker_id: str) -> bool:
    r = s.execute(
        text("UPDATE jobs SET status='running', started_at=COALESCE(started_at, now()) "
             "WHERE id=:id AND worker_id=:w AND status IN ('leased','running')"),
        {"id": job_id, "w": worker_id},
    )
    return r.rowcount == 1


def renew_lease(s: Session, job_id: uuid.UUID, worker_id: str, lease_seconds: int = 120) -> bool:
    """False => the lease was lost (expired and re-claimed): the caller MUST stop work."""
    r = s.execute(
        text("UPDATE jobs SET lease_expires_at = now() + make_interval(secs => :l) "
             "WHERE id=:id AND worker_id=:w AND status IN ('leased','running')"),
        {"id": job_id, "w": worker_id, "l": lease_seconds},
    )
    return r.rowcount == 1


def set_progress(s: Session, job_id: uuid.UUID, worker_id: str, pct: int) -> bool:
    r = s.execute(
        text("UPDATE jobs SET progress=:p WHERE id=:id AND worker_id=:w AND status IN ('leased','running')"),
        {"id": job_id, "w": worker_id, "p": max(0, min(100, int(pct)))},
    )
    return r.rowcount == 1


def complete(s: Session, job_id: uuid.UUID, worker_id: str, output_ref: dict[str, Any] | None = None) -> bool:
    r = s.execute(
        text("UPDATE jobs SET status='completed', progress=100, completed_at=now(), lease_expires_at=NULL, "
             "output_ref=CAST(:o AS jsonb), last_error=NULL "
             "WHERE id=:id AND worker_id=:w AND status IN ('leased','running')"),
        {"id": job_id, "w": worker_id, "o": _json(output_ref)},
    )
    return r.rowcount == 1


def fail(s: Session, job_id: uuid.UUID, worker_id: str, error: str, *, retryable: bool = True) -> str | None:
    """Record a failure. Returns the new status ('retry' | 'dead-letter') or None if the lease was lost."""
    row = s.execute(
        text(
            """
            UPDATE jobs SET
              retry_count = retry_count + 1,
              last_error = :err,
              lease_expires_at = NULL,
              status = CASE WHEN :retryable AND retry_count + 1 <= max_retries THEN 'retry' ELSE 'dead-letter' END,
              available_at = CASE WHEN :retryable AND retry_count + 1 <= max_retries
                  THEN now() + make_interval(secs => LEAST(3600, 30 * power(2, retry_count))) ELSE available_at END,
              completed_at = CASE WHEN :retryable AND retry_count + 1 <= max_retries THEN NULL ELSE now() END
            WHERE id=:id AND worker_id=:w AND status IN ('leased','running')
            RETURNING status
            """
        ),
        {"id": job_id, "w": worker_id, "err": error[:2000], "retryable": retryable},
    ).first()
    return row[0] if row else None


def release(s: Session, job_id: uuid.UUID, worker_id: str) -> bool:
    """Graceful shutdown: hand the job back WITHOUT consuming a retry."""
    r = s.execute(
        text("UPDATE jobs SET status='pending', worker_id=NULL, lease_expires_at=NULL, started_at=NULL "
             "WHERE id=:id AND worker_id=:w AND status IN ('leased','running')"),
        {"id": job_id, "w": worker_id},
    )
    return r.rowcount == 1


def recover_expired(s: Session) -> int:
    """Return jobs whose worker vanished to 'retry' (or dead-letter after max_retries)."""
    r = s.execute(
        text(
            """
            UPDATE jobs SET
              retry_count = retry_count + 1,
              last_error = COALESCE(last_error, '') || ' [lease expired for worker ' || COALESCE(worker_id,'?') || ']',
              status = CASE WHEN retry_count + 1 <= max_retries THEN 'retry' ELSE 'dead-letter' END,
              available_at = now(),
              worker_id = NULL, lease_expires_at = NULL,
              completed_at = CASE WHEN retry_count + 1 <= max_retries THEN NULL ELSE now() END
            WHERE status IN ('leased','running') AND lease_expires_at < now()
            """
        )
    )
    return r.rowcount


def cancel(s: Session, job_id: uuid.UUID) -> bool:
    r = s.execute(
        text("UPDATE jobs SET status='cancelled', completed_at=now(), lease_expires_at=NULL "
             "WHERE id=:id AND status IN ('pending','retry','leased','running')"),
        {"id": job_id},
    )
    return r.rowcount == 1


def requeue(s: Session, job_id: uuid.UUID) -> bool:
    """Manual retry from the dashboard (failed / dead-letter / cancelled -> pending)."""
    r = s.execute(
        text("UPDATE jobs SET status='pending', retry_count=0, available_at=now(), completed_at=NULL, "
             "worker_id=NULL, lease_expires_at=NULL, progress=0 "
             "WHERE id=:id AND status IN ('failed','dead-letter','cancelled')"),
        {"id": job_id},
    )
    return r.rowcount == 1


def is_cancelled(s: Session, job_id: uuid.UUID) -> bool:
    return s.execute(text("SELECT status='cancelled' FROM jobs WHERE id=:id"), {"id": job_id}).scalar() is True


def purge_old(s: Session, days: int) -> int:
    r = s.execute(
        text("DELETE FROM jobs WHERE status IN ('completed','cancelled') AND completed_at < :cut"),
        {"cut": utcnow() - timedelta(days=days)},
    )
    return r.rowcount


def stats(s: Session) -> dict[str, int]:
    rows = s.execute(text("SELECT status, count(*) FROM jobs GROUP BY status")).all()
    return {k: int(v) for k, v in rows}


def _json(v: dict[str, Any] | None) -> str | None:
    import json

    return None if v is None else json.dumps(v, default=str)
