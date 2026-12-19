"""Worker loop: claims due jobs from Postgres, runs them, retries with backoff and jitter.

A job that keeps failing raises an alert instead of retrying forever.
"""

import logging
import signal
import time

import httpx

from stillalive import alerts, events
from stillalive.adapters.base import AdapterError, AuthError, ProviderUnavailable
from stillalive.config import get_settings
from stillalive.db import session_scope
from stillalive.jobs import queue
from stillalive.jobs.handlers import HANDLERS, OWN_TRANSACTION, schedule_planner
from stillalive.models import Job, Resource

log = logging.getLogger("stillalive.worker")


def run_job(session, job: Job) -> None:
    fn = HANDLERS.get(job.type)
    if fn is None:
        queue.fail(job, f"no handler for job type '{job.type}'", retryable=False)
        return
    try:
        if job.type in OWN_TRANSACTION:
            fn(session, job)
        else:
            with session.begin_nested():
                fn(session, job)
    except ProviderUnavailable as exc:
        _failed(session, job, str(exc), retryable=True, retry_after=exc.retry_after)
    except AuthError as exc:
        _failed(session, job, str(exc), retryable=False)
    except (AdapterError, LookupError) as exc:
        _failed(session, job, str(exc), retryable=False)
    except Exception as exc:  # unexpected bugs: retry, then alert
        log.exception("job %s (%s) crashed", job.id, job.type)
        _failed(session, job, f"{type(exc).__name__}: {exc}", retryable=True)
    else:
        queue.complete(job)


def _failed(session, job: Job, error: str, *, retryable: bool, retry_after: float | None = None) -> None:
    gave_up = queue.fail(job, error, retryable=retryable, retry_after=retry_after)
    resource = session.get(Resource, job.resource_id) if job.resource_id else None
    events.record(
        session,
        "job_failed" if gave_up else "job_retry",
        resource=resource,
        job_id=job.id,
        job_type=job.type,
        attempts=job.attempts,
        error=error,
    )
    if gave_up and resource is not None:
        alerts.dispatch(
            session,
            resource.project.user,
            alerts.Alert(
                subject=f"{resource.name}: automated {job.type.replace('_', ' ')} keeps failing",
                body=(
                    f"Stillalive could not complete '{job.type}' for {resource.provider} "
                    f"'{resource.name}' after {job.attempts} attempts.\n\nLast error: {error}\n\n"
                    "Check the resource on the provider's dashboard; automated protection may not "
                    "be working for it."
                ),
                dedupe_key=f"job-failed:{job.id}",
                priority="high",
            ),
            resource=resource,
        )


def tick(batch_size: int | None = None) -> int:
    """Run one batch of due jobs. Returns how many were processed."""
    batch_size = batch_size or get_settings().worker_batch_size
    with session_scope() as session:
        schedule_planner(session)
    with session_scope() as session:
        jobs = queue.claim(session, batch_size)
        job_ids = [j.id for j in jobs]
    for job_id in job_ids:
        with session_scope() as session:
            job = session.get(Job, job_id)
            if job is not None:
                run_job(session, job)
    return len(job_ids)


def heartbeat() -> None:
    url = get_settings().heartbeat_url
    if not url:
        return
    try:
        httpx.get(url, timeout=5)
    except httpx.HTTPError as exc:
        log.warning("heartbeat failed: %s", exc)


def run_forever() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    poll = get_settings().worker_poll_seconds
    last_beat = 0.0
    log.info("worker started")
    while not stopping:
        processed = tick()
        if time.monotonic() - last_beat > 60:
            heartbeat()
            last_beat = time.monotonic()
        if not processed:
            time.sleep(poll)
    log.info("worker stopped")


if __name__ == "__main__":
    run_forever()
