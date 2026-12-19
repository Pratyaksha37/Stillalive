"""Postgres-backed job queue. Jobs survive restarts; idempotency keys stop double actions."""

import random
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from stillalive.config import get_settings
from stillalive.db import utcnow
from stillalive.models import Job, JobStatus

LOCK_FOR = timedelta(minutes=10)
BACKOFF_BASE = 30.0
BACKOFF_CAP = 6 * 3600.0


def enqueue(
    session: Session,
    type: str,
    *,
    key: str,
    resource_id: str | None = None,
    run_at: datetime | None = None,
    payload: dict | None = None,
    status: JobStatus = JobStatus.queued,
) -> Job | None:
    """Insert a job unless one with the same idempotency key already exists."""
    existing = session.scalar(select(Job).where(Job.idempotency_key == key))
    if existing is not None:
        return None
    job = Job(
        type=type,
        idempotency_key=key,
        resource_id=resource_id,
        run_at=run_at or utcnow(),
        payload=payload or {},
        status=status,
    )
    try:
        with session.begin_nested():
            session.add(job)
            session.flush()
    except IntegrityError:
        return None
    return job


def claim(session: Session, limit: int, now: datetime | None = None) -> list[Job]:
    now = now or utcnow()
    stmt = (
        select(Job)
        .where(
            Job.status.in_([JobStatus.queued, JobStatus.running]),
            Job.run_at <= now,
            or_(Job.locked_until.is_(None), Job.locked_until < now),
        )
        .order_by(Job.run_at)
        .limit(limit)
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    jobs = list(session.scalars(stmt))
    for job in jobs:
        job.status = JobStatus.running
        job.attempts += 1
        job.locked_until = now + LOCK_FOR
    session.flush()
    return jobs


def complete(job: Job) -> None:
    job.status = JobStatus.succeeded
    job.locked_until = None
    job.finished_at = utcnow()
    job.last_error = None


def backoff_seconds(attempts: int, retry_after: float | None = None) -> float:
    delay = min(BACKOFF_CAP, BACKOFF_BASE * (2 ** max(0, attempts - 1)))
    delay = delay * (0.5 + random.random() / 2)  # jitter
    return max(delay, retry_after or 0.0)


def fail(job: Job, error: str, *, retryable: bool, retry_after: float | None = None) -> bool:
    """Record a failure. Returns True if the job gave up for good (caller raises an alert)."""
    job.last_error = error[:2000]
    job.locked_until = None
    if retryable and job.attempts < get_settings().job_max_attempts:
        job.status = JobStatus.queued
        job.run_at = utcnow() + timedelta(seconds=backoff_seconds(job.attempts, retry_after))
        return False
    job.status = JobStatus.failed
    job.finished_at = utcnow()
    return True
