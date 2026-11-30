"""Generic job runner used by BOTH the Pi worker (direct DB) and, later, the tower worker.

Per job: claim -> start lease-renewal thread -> run handler -> complete/fail. SIGTERM/SIGINT stop
polling, give running handlers a grace period, then release the job back to the queue without
consuming a retry (so stopping the tower never corrupts or burns a job).
"""

from __future__ import annotations

import logging
import signal
import socket
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from sqlalchemy import Engine, text

from backend.services import jobs as q
from database.session import session_factory

log = logging.getLogger("sip.worker")


class JobCancelled(Exception):
    pass


class LeaseLost(Exception):
    pass


class NonRetryable(Exception):
    """Raise from a handler for permanent failures (bad input, auth error)."""


class JobContext:
    def __init__(self, runner: JobRunner, job: dict[str, Any]) -> None:
        self.runner, self.job = runner, job
        self.id: uuid.UUID = job["id"]
        self.input: dict[str, Any] = job.get("input_ref") or {}
        self.entity_id: int | None = job.get("entity_id")
        self.lease_lost = threading.Event()

    def progress(self, pct: int) -> None:
        with self.runner.sf() as s:
            ok = q.set_progress(s, self.id, self.runner.worker_id, pct)
            cancelled = q.is_cancelled(s, self.id)
            s.commit()
        if cancelled:
            raise JobCancelled()
        if not ok:
            raise LeaseLost()

    def check(self) -> None:
        """Handlers call this in loops so a lost lease / shutdown aborts promptly."""
        if self.lease_lost.is_set():
            raise LeaseLost()
        if self.runner.stop_event.is_set():
            raise InterruptedError("shutdown requested")


Handler = Callable[[JobContext], dict[str, Any] | None]


class JobRunner:
    def __init__(
        self,
        engine: Engine,
        handlers: dict[str, Handler],
        *,
        queue: str = "pi",
        worker_id: str | None = None,
        kind: str = "pi",
        concurrency: int = 2,
        lease_seconds: int = 120,
        poll_interval: float = 3.0,
        capabilities: dict[str, Any] | None = None,
        version: str = "0.1.0",
    ) -> None:
        self.sf = session_factory(engine)
        self.handlers = handlers
        self.queue, self.kind = queue, kind
        self.worker_id = worker_id or f"{kind}-{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
        self.concurrency, self.lease, self.poll = concurrency, lease_seconds, poll_interval
        self.capabilities, self.version = capabilities or {}, version
        self.stop_event = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="job")
        self._inflight: dict[Future, uuid.UUID] = {}

    # --------------------------------------------------------------------- lifecycle
    def install_signal_handlers(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: self.stop_event.set())

    def run_forever(self, grace_seconds: float = 30.0) -> None:
        log.info("worker started", extra={"worker_id": self.worker_id, "queue": self.queue})
        last_recover = 0.0
        while not self.stop_event.is_set():
            self._heartbeat()
            if time.monotonic() - last_recover > 30:
                with self.sf() as s:
                    n = q.recover_expired(s)
                    s.commit()
                if n:
                    log.warning("recovered expired jobs", extra={"count": n})
                last_recover = time.monotonic()
            self._reap()
            free = self.concurrency - len(self._inflight)
            if free > 0 and self.process_once(limit=free) == 0:
                self.stop_event.wait(self.poll)
            else:
                self.stop_event.wait(0.05)
        self.shutdown(grace_seconds)

    def process_once(self, limit: int = 1) -> int:
        with self.sf() as s:
            claimed = q.claim(s, self.worker_id, queue=self.queue, job_types=list(self.handlers),
                              lease_seconds=self.lease, limit=limit)
            s.commit()
        for job in claimed:
            fut = self._pool.submit(self._execute, job)
            self._inflight[fut] = job["id"]
        return len(claimed)

    def drain(self, timeout: float = 60.0) -> None:
        """Test helper: wait for in-flight jobs."""
        end = time.monotonic() + timeout
        while self._inflight and time.monotonic() < end:
            self._reap()
            time.sleep(0.02)

    def shutdown(self, grace_seconds: float) -> None:
        log.info("worker stopping", extra={"inflight": len(self._inflight)})
        end = time.monotonic() + grace_seconds
        while self._inflight and time.monotonic() < end:
            self._reap()
            time.sleep(0.1)
        # anything still running is handed back untouched (no retry consumed)
        for jid in list(self._inflight.values()):
            with self.sf() as s:
                q.release(s, jid, self.worker_id)
                s.commit()
        self._pool.shutdown(wait=False, cancel_futures=True)
        with self.sf() as s:
            s.execute(text("DELETE FROM worker_heartbeats WHERE worker_id=:w"), {"w": self.worker_id})
            s.commit()

    # --------------------------------------------------------------------- internals
    def _reap(self) -> None:
        for fut in [f for f in self._inflight if f.done()]:
            self._inflight.pop(fut, None)

    def _heartbeat(self, current: uuid.UUID | None = None) -> None:
        try:
            with self.sf() as s:
                s.execute(
                    text(
                        """INSERT INTO worker_heartbeats (worker_id, kind, host, version, capabilities, current_job_id)
                           VALUES (:w, :k, :h, :v, CAST(:c AS jsonb), :j)
                           ON CONFLICT (worker_id) DO UPDATE SET last_seen = now(), version = EXCLUDED.version,
                             capabilities = EXCLUDED.capabilities, current_job_id = EXCLUDED.current_job_id"""
                    ),
                    {"w": self.worker_id, "k": self.kind, "h": socket.gethostname(), "v": self.version,
                     "c": __import__("json").dumps(self.capabilities), "j": current},
                )
                s.commit()
        except Exception:  # heartbeat must never kill the worker
            log.exception("heartbeat failed")

    def _renew_loop(self, ctx: JobContext, done: threading.Event) -> None:
        interval = max(self.lease / 3.0, 0.2)
        while not done.wait(interval):
            try:
                with self.sf() as s:
                    ok = q.renew_lease(s, ctx.id, self.worker_id, self.lease)
                    s.commit()
                if not ok:
                    ctx.lease_lost.set()
                    return
                self._heartbeat(ctx.id)
            except Exception:
                log.exception("lease renewal failed")

    def _execute(self, job: dict[str, Any]) -> None:
        ctx = JobContext(self, job)
        handler = self.handlers[job["job_type"]]
        done = threading.Event()
        threading.Thread(target=self._renew_loop, args=(ctx, done), daemon=True).start()
        try:
            with self.sf() as s:
                if not q.mark_running(s, ctx.id, self.worker_id):
                    s.commit()
                    return
                s.commit()
            out = handler(ctx)
            ctx.check()
            with self.sf() as s:
                ok = q.complete(s, ctx.id, self.worker_id, out)
                s.commit()
            if not ok:
                log.warning("completion rejected (lease lost)", extra={"job_id": str(ctx.id)})
        except JobCancelled:
            log.info("job cancelled", extra={"job_id": str(ctx.id)})
        except (LeaseLost, InterruptedError):
            log.warning("job interrupted", extra={"job_id": str(ctx.id)})
            with self.sf() as s:
                q.release(s, ctx.id, self.worker_id)
                s.commit()
        except NonRetryable as exc:
            self._fail(ctx, f"{type(exc).__name__}: {exc}", False)
        except Exception as exc:
            retryable = getattr(exc, "retryable", True)
            log.exception("job failed", extra={"job_id": str(ctx.id), "job_type": job["job_type"]})
            self._fail(ctx, f"{type(exc).__name__}: {exc}", retryable)
        finally:
            done.set()

    def _fail(self, ctx: JobContext, err: str, retryable: bool) -> None:
        with self.sf() as s:
            q.fail(s, ctx.id, self.worker_id, err, retryable=retryable)
            s.commit()
