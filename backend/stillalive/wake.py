"""Dependency-ordered wake: database first, then API, then frontend; ready only when the
end-to-end check passes."""

import logging
import time
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive import budget, events, healthcheck, lifecycle
from stillalive.adapters.base import AdapterError, AuthError, ProviderUnavailable
from stillalive.db import session_scope, utcnow
from stillalive.graph import wake_levels
from stillalive.jobs import queue
from stillalive.models import Project, Resource, Wake, WakeStatus

log = logging.getLogger(__name__)

WAKE_TIMEOUT = timedelta(minutes=3)
RETRY_EVERY = 3.0


def active_wake(session: Session, project: Project) -> Wake | None:
    cutoff = utcnow() - WAKE_TIMEOUT
    return session.scalars(
        select(Wake)
        .where(Wake.project_id == project.id, Wake.status == WakeStatus.waking, Wake.started_at > cutoff)
        .order_by(Wake.started_at.desc())
    ).first()


def last_wake(session: Session, project: Project) -> Wake | None:
    return session.scalars(
        select(Wake).where(Wake.project_id == project.id).order_by(Wake.started_at.desc())
    ).first()


def start_wake(session: Session, project: Project, trigger: str = "visit") -> tuple[Wake, bool]:
    """Return the running wake for the project, or start one. The bool says if it is new."""
    running = active_wake(session, project)
    if running is not None:
        return running, False
    wake = Wake(project_id=project.id, trigger=trigger)
    session.add(wake)
    session.flush()
    queue.enqueue(session, "wake", key=f"wake:{wake.id}", payload={"wake_id": wake.id})
    events.record(session, "wake_started", user_id=project.user_id, project_id=project.id, trigger=trigger)
    return wake, True


def _save(wake_id: str, **changes) -> None:
    """Commit progress immediately so visitors polling the status see each step."""
    with session_scope() as s:
        wake = s.get(Wake, wake_id)
        if wake is None:
            return
        for key, value in changes.items():
            setattr(wake, key, value)


def run_wake(
    wake_id: str,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> WakeStatus:
    with session_scope() as s:
        wake = s.get(Wake, wake_id)
        if wake is None or wake.status is not WakeStatus.waking:
            return wake.status if wake else WakeStatus.failed
        project_id = wake.project_id
        resources = list(s.get(Project, project_id).resources)
        graph = {r.id: list(r.depends_on or []) for r in resources}
        levels = wake_levels(graph)
        names = {r.id: r.name for r in resources}

    deadline = clock() + WAKE_TIMEOUT.total_seconds()
    steps: list[dict] = []

    for level in levels:
        for resource_id in level:
            step = {
                "resource_id": resource_id,
                "name": names.get(resource_id, resource_id),
                "status": "waking",
            }
            steps.append(step)
            _save(wake_id, steps=[dict(x) for x in steps])
            ok, detail = _wake_resource(resource_id, deadline, sleep, clock)
            step.update(status="awake" if ok else "failed", detail=detail)
            _save(wake_id, steps=[dict(x) for x in steps])
            if not ok:
                return _finish(wake_id, steps, timed_out=clock() >= deadline, detail=detail)

    check_step = {"name": "end-to-end check", "status": "checking"}
    steps.append(check_step)
    _save(wake_id, steps=[dict(x) for x in steps])
    last_detail = ""
    while True:
        with session_scope() as s:
            result = healthcheck.run_check(s.get(Project, project_id))
        last_detail = result.detail
        if result.ok:
            check_step.update(status="passed", detail=result.detail)
            return _finish(wake_id, steps, ready=True, detail=result.detail)
        if result.reason in ("rejected_text", "not_configured", "model_quota", "login_failed"):
            check_step.update(status="failed", detail=result.detail)
            return _finish(wake_id, steps, detail=result.detail)
        if clock() + RETRY_EVERY >= deadline:
            check_step.update(status="failed", detail=result.detail)
            return _finish(wake_id, steps, timed_out=True, detail=last_detail)
        sleep(RETRY_EVERY)


def _wake_resource(resource_id: str, deadline: float, sleep, clock) -> tuple[bool, str]:
    detail = ""
    while True:
        with session_scope() as s:
            resource = s.get(Resource, resource_id)
            try:
                adapter = lifecycle.get_adapter(s, resource, "wake")
                result = adapter.wake(resource)
                detail = result.detail
                if result.ok:
                    st = lifecycle.ensure_state(s, resource)
                    if result.activity_at:
                        st.last_activity_at = result.activity_at
                        budget.record_awake(s, resource, result.activity_at, "wake")
                    events.record(
                        s, "wake", resource=resource, ok=True, detail=detail, response=result.response
                    )
                    return True, detail
            except (ProviderUnavailable, AdapterError) as exc:
                detail = str(exc)
            except AuthError as exc:
                return False, str(exc)
        if clock() + RETRY_EVERY >= deadline:
            return False, f"Timed out waking: {detail}"
        sleep(RETRY_EVERY)


def _finish(
    wake_id: str, steps: list[dict], *, ready: bool = False, timed_out: bool = False, detail: str = ""
):
    status = WakeStatus.ready if ready else WakeStatus.timeout if timed_out else WakeStatus.failed
    with session_scope() as s:
        wake = s.get(Wake, wake_id)
        wake.status = status
        wake.steps = [dict(x) for x in steps]
        wake.detail = detail
        wake.finished_at = utcnow()
        project = s.get(Project, wake.project_id)
        events.record(
            s,
            "wake_finished",
            user_id=project.user_id,
            project_id=project.id,
            status=status.value,
            seconds=wake.seconds,
            detail=detail,
        )
        if status is WakeStatus.timeout:
            log.warning("slow wake for project %s: %s", project.id, detail)
    return status
