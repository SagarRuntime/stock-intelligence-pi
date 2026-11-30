"""Operational tables: job queue, alerts, users/tokens, provider state, settings, audit, health."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.models.base import PRICE, Base

JOB_STATUSES = ("pending", "leased", "running", "completed", "failed", "retry", "cancelled", "dead-letter")


class Job(Base):
    """Database-backed queue. Claiming uses ``FOR UPDATE SKIP LOCKED`` (see backend/services/jobs.py).

    ``dedupe_key`` + partial unique index = idempotent enqueue: the same logical job cannot be
    queued twice while a previous copy is still active.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','leased','running','completed','failed','retry','cancelled','dead-letter')",
            name="status_valid",
        ),
        CheckConstraint("progress BETWEEN 0 AND 100", name="progress_range"),
        CheckConstraint("retry_count >= 0", name="retry_nonneg"),
        Index(
            "ix_jobs_claim",
            "queue",
            "priority",
            "available_at",
            postgresql_where=text("status IN ('pending','retry')"),
        ),
        Index("ix_jobs_lease", "lease_expires_at", postgresql_where=text("status IN ('leased','running')")),
        Index("ix_jobs_type_status", "job_type", "status"),
        Index("ix_jobs_created", "created_at"),
        Index(
            "uq_jobs_active_dedupe",
            "dedupe_key",
            unique=True,
            postgresql_where=text("status IN ('pending','leased','running','retry') AND dedupe_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_type: Mapped[str] = mapped_column(String(40))
    queue: Mapped[str] = mapped_column(String(16), default="pi", server_default="pi")  # 'pi' | 'tower'
    entity_id: Mapped[int | None] = mapped_column(BigInteger)
    priority: Mapped[int] = mapped_column(Integer, default=100, server_default="100")  # lower = sooner
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    progress: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_retries: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    last_error: Mapped[str | None] = mapped_column(Text)
    input_ref: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    output_ref: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    algo_version: Mapped[str | None] = mapped_column(String(40))
    dedupe_key: Mapped[str | None] = mapped_column(String(200))


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # pi | tower
    host: Mapped[str | None] = mapped_column(String(120))
    version: Mapped[str | None] = mapped_column(String(40))
    capabilities: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # gpu, vram, models ...
    current_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AlertEvent(Base):
    """Permanent trigger history. Never deleted by retention jobs."""

    __tablename__ = "alert_events"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_alert_events_dedupe_key"),
        Index("ix_alert_events_inst_time", "instrument_id", "triggered_at"),
        Index("ix_alert_events_type_time", "trigger_type", "triggered_at"),
        Index("ix_alert_events_notify", "notification_status", postgresql_where=text("notification_status IN ('PENDING','FAILED')")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"))
    exchange: Mapped[str] = mapped_column(String(3))
    trigger_type: Mapped[str] = mapped_column(String(32))
    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # data timestamp
    trigger_price: Mapped[Decimal] = mapped_column(PRICE)
    zone_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    zone_low: Mapped[Decimal | None] = mapped_column(PRICE)
    zone_high: Mapped[Decimal | None] = mapped_column(PRICE)
    strength: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    invalidation_level: Mapped[Decimal | None] = mapped_column(PRICE)
    distance_pct: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    reasons: Mapped[list[str]] = mapped_column(JSONB)
    indicator_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    fundamental_ref: Mapped[str | None] = mapped_column(String(100))
    sector_ref: Mapped[str | None] = mapped_column(String(100))
    algo_version: Mapped[str] = mapped_column(String(20))
    config_hash: Mapped[str] = mapped_column(String(16))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    dedupe_key: Mapped[str] = mapped_column(String(200))
    notification_status: Mapped[str] = mapped_column(String(12), default="PENDING", server_default="PENDING")
    notification_detail: Mapped[str | None] = mapped_column(Text)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AlertState(Base):
    """State machine per (instrument, side). Drives state-transition alerts and cooldowns.

    side='SUPPORT'    states: NEUTRAL -> APPROACHING -> IN_ZONE -> CONFIRMED | BROKEN -> (reclaimed) NEUTRAL
    side='RESISTANCE' states: NEUTRAL -> APPROACHING -> BROKE_OUT -> NEUTRAL
    """

    __tablename__ = "alert_state"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    side: Mapped[str] = mapped_column(String(10), primary_key=True)
    state: Mapped[str] = mapped_column(String(16), default="NEUTRAL")
    zone_low: Mapped[Decimal | None] = mapped_column(PRICE)
    zone_high: Mapped[Decimal | None] = mapped_column(PRICE)
    last_trigger_type: Mapped[str | None] = mapped_column(String(32))
    last_trigger_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_by_type: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AlertOutcome(Base):
    """Forward performance of a trigger (Phase 4 fills this; table exists from day one)."""

    __tablename__ = "alert_outcomes"
    __table_args__ = (UniqueConstraint("alert_id", "horizon_days", name="uq_alert_outcome"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    alert_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("alert_events.id", ondelete="CASCADE"))
    horizon_days: Mapped[int] = mapped_column(Integer)
    evaluated_on: Mapped[date | None] = mapped_column(Date)
    return_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    mfe_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    mae_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    support_held: Mapped[bool | None] = mapped_column(Boolean)
    invalidated: Mapped[bool | None] = mapped_column(Boolean)
    days_to_target: Mapped[int | None] = mapped_column(Integer)
    vs_nifty_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    vs_sector_pct: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('admin','viewer','worker')", name="role_valid"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(10), default="viewer")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ApiToken(Base):
    __tablename__ = "api_tokens"
    __table_args__ = (Index("ix_api_tokens_hash", "token_hash", unique=True),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(80))
    token_hash: Mapped[str] = mapped_column(String(64))  # HMAC-SHA256 hex
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProviderState(Base):
    __tablename__ = "provider_state"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    status: Mapped[str] = mapped_column(String(12), default="UNKNOWN")  # OK|DEGRADED|DOWN|DEMO|UNKNOWN
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cursors: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProviderRequestLog(Base):
    __tablename__ = "provider_request_log"
    __table_args__ = (Index("ix_provider_log_time", "provider", "requested_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider: Mapped[str] = mapped_column(String(30))
    endpoint: Mapped[str] = mapped_column(String(200))
    params_digest: Mapped[str | None] = mapped_column(String(64))
    status_code: Mapped[int | None] = mapped_column(Integer)
    ok: Mapped[bool] = mapped_column(Boolean)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    rows: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    checksum: Mapped[str | None] = mapped_column(String(64))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IngestionProgress(Base):
    """Per-instrument per-dataset watermark: drives incremental updates and the progress UI."""

    __tablename__ = "ingestion_progress"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    dataset: Mapped[str] = mapped_column(String(20), primary_key=True)  # 'daily' | '5m'
    status: Mapped[str] = mapped_column(String(12), default="PENDING")  # PENDING|DONE|FAILED
    last_data_date: Mapped[date | None] = mapped_column(Date)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    payload_checksum: Mapped[str | None] = mapped_column(String(64))
    rows_total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class DataQualityIssue(Base):
    __tablename__ = "data_quality_issues"
    __table_args__ = (
        UniqueConstraint("instrument_id", "issue_type", "ref_date", name="uq_dq_issue"),
        Index("ix_dq_open", "resolved_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    issue_type: Mapped[str] = mapped_column(String(30))  # MISSING_CANDLE|OUTLIER|STALE|ACTION_GAP
    ref_date: Mapped[date | None] = mapped_column(Date)
    severity: Mapped[str] = mapped_column(String(8), default="WARN")
    detail: Mapped[str | None] = mapped_column(Text)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[str | None] = mapped_column(String(60))


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_time", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actor: Mapped[str | None] = mapped_column(String(60))
    action: Mapped[str] = mapped_column(String(60))
    target: Mapped[str | None] = mapped_column(String(200))
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ip: Mapped[str | None] = mapped_column(String(64))


class HealthCheck(Base):
    __tablename__ = "health_checks"
    __table_args__ = (Index("ix_health_time", "component", "checked_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    component: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(8))  # OK|WARN|FAIL
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BackupRecord(Base):
    __tablename__ = "backup_records"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))  # daily|weekly
    path: Mapped[str] = mapped_column(String(400))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
