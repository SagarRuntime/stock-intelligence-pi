"""Job-queue integration tests on a real PostgreSQL (SKIP LOCKED semantics can't be mocked)."""

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.services import jobs as q
from workers.runner import JobRunner, NonRetryable


def sf(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


def test_enqueue_dedupes_active_jobs(engine):
    with sf(engine)() as s:
        a = q.enqueue(s, "x", dedupe_key="k1")
        b = q.enqueue(s, "x", dedupe_key="k1")
        s.commit()
    assert a is not None and b is None


def test_dedupe_released_after_completion(engine):
    S = sf(engine)
    with S() as s:
        a = q.enqueue(s, "x", dedupe_key="k2")
        s.commit()
        j = q.claim(s, "w1")[0]
        q.mark_running(s, j["id"], "w1")
        q.complete(s, j["id"], "w1", {"ok": 1})
        s.commit()
        assert q.enqueue(s, "x", dedupe_key="k2") is not None
        s.commit()
    assert a is not None


def test_priority_order(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "t", priority=500, input_ref={"n": "low"})
        q.enqueue(s, "t", priority=1, input_ref={"n": "high"})
        q.enqueue(s, "t", priority=50, input_ref={"n": "mid"})
        s.commit()
        got = [q.claim(s, "w")[0]["input_ref"]["n"] for _ in range(3)]
        s.commit()
    assert got == ["high", "mid", "low"]


def test_concurrent_claims_never_duplicate(engine):
    S = sf(engine)
    n_jobs = 60
    n_workers = int(os.environ.get("SIP_TEST_QUEUE_WORKERS", "8"))  # lower only on thread-starved CI sandboxes
    with S() as s:
        for i in range(n_jobs):
            q.enqueue(s, "t", entity_id=i)
        s.commit()
    claimed: list[uuid.UUID] = []
    lock = threading.Lock()

    def worker(name):
        mine = []
        while True:
            with S() as s:
                rows = q.claim(s, name, limit=3)
                s.commit()
            if not rows:
                break
            mine += [r["id"] for r in rows]
        with lock:
            claimed.extend(mine)

    with ThreadPoolExecutor(n_workers) as ex:
        list(ex.map(worker, [f"w{i}" for i in range(n_workers)]))
    assert len(claimed) == n_jobs
    assert len(set(claimed)) == n_jobs  # no job handed to two workers


def test_expired_lease_is_recovered_and_old_owner_fenced(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "t")
        s.commit()
        j = q.claim(s, "tower-1", lease_seconds=60)[0]
        q.mark_running(s, j["id"], "tower-1")
        s.execute(text("UPDATE jobs SET lease_expires_at = now() - interval '1 second' WHERE id=:i"), {"i": j["id"]})
        s.commit()
        assert q.recover_expired(s) == 1
        s.commit()
        st = s.execute(text("SELECT status, retry_count, worker_id FROM jobs WHERE id=:i"), {"i": j["id"]}).one()
        assert st.status == "retry" and st.retry_count == 1 and st.worker_id is None
        # another worker takes it; the original (zombie) worker can no longer change anything
        j2 = q.claim(s, "tower-2")[0]
        assert j2["id"] == j["id"]
        assert q.complete(s, j["id"], "tower-1", {"stale": True}) is False
        assert q.renew_lease(s, j["id"], "tower-1") is False
        assert q.complete(s, j["id"], "tower-2", {"ok": True}) is True
        s.commit()


def test_retry_backoff_then_dead_letter(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "t", max_retries=2)
        s.commit()
        seen = []
        for _ in range(3):
            s.execute(text("UPDATE jobs SET available_at = now() WHERE status='retry'"))
            j = q.claim(s, "w")[0]
            q.mark_running(s, j["id"], "w")
            seen.append(q.fail(s, j["id"], "w", "boom"))
            s.commit()
        assert seen == ["retry", "retry", "dead-letter"]
        row = s.execute(text("SELECT last_error, retry_count FROM jobs")).one()
        assert row.last_error == "boom" and row.retry_count == 3


def test_retry_not_claimable_until_backoff_elapsed(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "t")
        s.commit()
        j = q.claim(s, "w")[0]
        q.mark_running(s, j["id"], "w")
        q.fail(s, j["id"], "w", "e")
        s.commit()
        assert q.claim(s, "w") == []  # backoff 30 s


def test_non_retryable_goes_straight_to_dead_letter(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "t")
        s.commit()
        j = q.claim(s, "w")[0]
        assert q.fail(s, j["id"], "w", "bad creds", retryable=False) == "dead-letter"
        s.commit()


def test_release_does_not_consume_retry(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "t")
        s.commit()
        j = q.claim(s, "w")[0]
        assert q.release(s, j["id"], "w")
        s.commit()
        row = s.execute(text("SELECT status, retry_count FROM jobs")).one()
        assert row.status == "pending" and row.retry_count == 0


def test_queue_isolation_pi_vs_tower(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "pdf_extraction", queue="tower")
        s.commit()
        assert q.claim(s, "pi-1", queue="pi") == []
        assert len(q.claim(s, "tower-1", queue="tower")) == 1


def test_requeue_and_cancel(engine):
    S = sf(engine)
    with S() as s:
        jid = q.enqueue(s, "t", max_retries=0)
        s.commit()
        j = q.claim(s, "w")[0]
        q.fail(s, j["id"], "w", "x")
        s.commit()
        assert q.requeue(s, jid)
        assert q.cancel(s, jid)
        s.commit()
        assert s.execute(text("SELECT status FROM jobs")).scalar() == "cancelled"


def test_runner_executes_handlers_end_to_end(engine):
    S = sf(engine)
    with S() as s:
        for i in range(5):
            q.enqueue(s, "ok", entity_id=i)
        q.enqueue(s, "perm", dedupe_key="p")
        q.enqueue(s, "flaky", dedupe_key="f")
        s.commit()
    done = []

    def ok(ctx):
        ctx.progress(50)
        done.append(ctx.entity_id)
        return {"echo": ctx.entity_id}

    def perm(ctx):
        raise NonRetryable("nope")

    def flaky(ctx):
        raise RuntimeError("temporary")

    r = JobRunner(engine, {"ok": ok, "perm": perm, "flaky": flaky}, concurrency=3, lease_seconds=30, poll_interval=0.05)
    for _ in range(4):
        r.process_once(limit=3)
        r.drain(10)
    with S() as s:
        st = {row.job_type: row for row in s.execute(text("SELECT job_type, status, progress, output_ref, last_error FROM jobs"))}
        stats = q.stats(s)
    assert sorted(done) == [0, 1, 2, 3, 4]
    assert stats["completed"] == 5 and stats.get("dead-letter") == 1 and stats.get("retry") == 1
    assert st["perm"].status == "dead-letter" and "nope" in st["perm"].last_error


def test_graceful_shutdown_releases_running_job(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "slow")
        s.commit()
    started = threading.Event()

    def slow(ctx):
        started.set()
        for _ in range(200):
            ctx.check()
            time.sleep(0.05)

    r = JobRunner(engine, {"slow": slow}, concurrency=1, lease_seconds=30, poll_interval=0.05)
    r.process_once()
    assert started.wait(5)
    r.stop_event.set()
    r.shutdown(grace_seconds=3)
    with S() as s:
        row = s.execute(text("SELECT status, retry_count, worker_id FROM jobs")).one()
    assert row.status == "pending" and row.retry_count == 0 and row.worker_id is None


def test_lease_is_renewed_during_long_job(engine):
    S = sf(engine)
    with S() as s:
        q.enqueue(s, "long")
        s.commit()

    def long(ctx):
        time.sleep(2.2)  # > lease (1 s): only survives if renewals work
        return {"done": True}

    r = JobRunner(engine, {"long": long}, concurrency=1, lease_seconds=1, poll_interval=0.05)
    r.process_once()
    time.sleep(1.6)
    with S() as s:
        assert q.recover_expired(s) == 0  # lease still valid thanks to renewal
        s.commit()
    r.drain(10)
    with S() as s:
        assert s.execute(text("SELECT status FROM jobs")).scalar() == "completed"
