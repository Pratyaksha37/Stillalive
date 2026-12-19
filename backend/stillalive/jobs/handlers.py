"""Job handlers. Each receives an open session and the job; raising means failure."""

from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive import events, lifecycle
from stillalive.config import get_settings
from stillalive.db import utcnow
from stillalive.jobs import queue
from stillalive.models import Job, Project, Resource
from stillalive.rules import stale_rules

Handler = Callable[[Session, Job], None]
HANDLERS: dict[str, Handler] = {}
# Handlers that commit their own progress in separate sessions (so visitors see each step).
OWN_TRANSACTION = {"wake", "migration_step"}


def handler(name: str):
    def register(fn: Handler) -> Handler:
        HANDLERS[name] = fn
        return fn

    return register


def _resource(session: Session, job: Job) -> Resource:
    resource = session.get(Resource, job.resource_id)
    if resource is None:
        raise LookupError(f"resource {job.resource_id} no longer exists")
    return resource


@handler("plan")
def plan(session: Session, job: Job) -> None:
    """Queue a refresh for every live resource. Runs every planner interval."""
    now = utcnow()
    window = now.strftime("%Y%m%d%H") + f"{now.minute // get_settings().planner_interval_minutes}"
    resources = session.scalars(select(Resource).join(Project).where(Project.archived.is_(False))).all()
    for resource in resources:
        queue.enqueue(session, "refresh", key=f"refresh:{resource.id}:{window}", resource_id=resource.id)
    for project in session.scalars(select(Project).where(Project.archived.is_(False))):
        hours = (project.health_check or {}).get("interval_hours")
        if hours:
            slot = int(now.timestamp() // (float(hours) * 3600))
            queue.enqueue(
                session,
                "health_check",
                key=f"health_check:{project.id}:{slot}",
                payload={"project_id": project.id},
            )
    day = now.strftime("%Y%m%d")
    for project in session.scalars(select(Project).where(Project.archived.is_(False))):
        queue.enqueue(
            session,
            "expiry_check",
            key=f"expiry_check:{project.id}:{day}",
            payload={"project_id": project.id},
        )
    for user_id in session.scalars(select(Project.user_id).distinct()):
        queue.enqueue(
            session,
            "digest",
            key=f"digest:{user_id}:{now:%G%V}",
            payload={"user_id": user_id},
            run_at=_digest_time(session, user_id, now),
        )
    for rule in stale_rules(now):
        queue.enqueue(
            session,
            "rule_review",
            key=f"rule_review:{rule.provider}:{rule.kind}:{now:%G%V}",
            payload={
                "provider": rule.provider,
                "kind": rule.kind,
                "verified_at": rule.verified_at.isoformat(),
            },
        )


@handler("refresh")
def refresh(session: Session, job: Job) -> None:
    lifecycle.refresh(session, _resource(session, job))


@handler("keep_safe")
def keep_safe(session: Session, job: Job) -> None:
    try:
        lifecycle.keep_safe(session, _resource(session, job), job.payload.get("reason", "scheduled"))
    except lifecycle.ActionsPaused:
        return


@handler("wake")
def wake(session: Session, job: Job) -> None:
    from stillalive.wake import run_wake

    run_wake(job.payload["wake_id"])


@handler("health_check")
def health_check(session: Session, job: Job) -> None:
    from stillalive import healthcheck

    project = session.get(Project, job.payload["project_id"])
    if project is None or project.archived:
        return
    result = healthcheck.run_check(project)
    events.record(
        session,
        "health_check",
        user_id=project.user_id,
        project_id=project.id,
        ok=result.ok,
        detail=result.detail,
        seconds=result.seconds,
        status=result.status,
        reason=result.reason,
    )
    if not result.ok and result.configured:
        from stillalive import alerts

        subject = (
            f"{project.name}: demo broken, model quota"
            if result.reason == "model_quota"
            else f"{project.name}: demo check failing"
        )
        alerts.dispatch(
            session,
            project.user,
            alerts.Alert(
                subject=subject,
                body=f"{result.detail}\n\nVisitors see the fallback page until this passes again.",
                dedupe_key=f"check-failed:{project.id}:{result.reason}:{utcnow():%Y%m%d}",
            ),
        )


@handler("warm_plan")
def warm_plan(session: Session, job: Job) -> None:
    """Every 10 minutes: queue warm-ups for open, budget-approved warm windows."""
    from stillalive import warming

    warming.schedule(session, utcnow())


@handler("warm")
def warm(session: Session, job: Job) -> None:
    from stillalive import warming

    warming.warm(session, job.payload["window_id"], job.payload["pool"])


@handler("migration_plan")
def migration_plan(session: Session, job: Job) -> None:
    from stillalive import migrate
    from stillalive.models import Migration

    resource = _resource(session, job)
    open_ = session.scalar(
        select(Migration).where(
            Migration.resource_id == resource.id,
            Migration.state.not_in(["completed", "rolled_back", "refused", "failed"]),
        )
    )
    if open_ is None:
        migrate.plan(session, resource, switch_target={})


@handler("migration_step")
def migration_step(session: Session, job: Job) -> None:
    from stillalive import migrate

    migrate.run(job.payload["migration_id"])


@handler("expiry_check")
def expiry_check(session: Session, job: Job) -> None:
    from stillalive import certs

    project = session.get(Project, job.payload["project_id"])
    if project is not None and not project.archived:
        certs.check_project(session, project, utcnow())


@handler("digest")
def digest(session: Session, job: Job) -> None:
    from stillalive import digest as weekly
    from stillalive.models import User

    user = session.get(User, job.payload["user_id"])
    if user is not None:
        weekly.send(session, user, utcnow())


def _digest_time(session: Session, user_id: str, now):
    """Monday 08:00 in the user's time zone, this ISO week."""
    from zoneinfo import ZoneInfo

    from stillalive.models import User

    user = session.get(User, user_id)
    tz = ZoneInfo((user.timezone if user else None) or "UTC")
    local = now.astimezone(tz)
    monday = (local - timedelta(days=local.weekday())).replace(hour=8, minute=0, second=0, microsecond=0)
    return monday


@handler("snapshot")
def snapshot(session: Session, job: Job) -> None:
    """Archive mode: keep a dump of a database before it expires or is deleted."""
    from pathlib import Path

    from stillalive import migrate
    from stillalive.dbops import PgDbOps

    resource = _resource(session, job)
    adapter = migrate._render(session, resource, "snapshot")
    path = Path(migrate.backup_dir()) / f"archive-{resource.id}-{utcnow():%Y%m%d}.dump"
    digest = PgDbOps().dump(adapter.connection_string(resource.external_id), path)
    events.record(
        session,
        "snapshot",
        resource=resource,
        detail=f"Archived a dump of '{resource.name}' to {path.name}.",
        sha256=digest,
        undo="Restore with pg_restore into any Postgres database.",
    )


@handler("rule_review")
def rule_review(session: Session, job: Job) -> None:
    events.record(
        session,
        "rule_review_needed",
        provider=job.payload["provider"],
        kind=job.payload["kind"],
        verified_at=job.payload["verified_at"],
        reason="Rule not verified for over 30 days; re-check the provider's documentation.",
    )


def schedule_planner(session: Session) -> None:
    now = utcnow()
    minutes = get_settings().planner_interval_minutes
    slot = now - timedelta(minutes=now.minute % minutes, seconds=now.second, microseconds=now.microsecond)
    queue.enqueue(session, "plan", key=f"plan:{slot:%Y%m%d%H%M}", run_at=slot)
    warm_slot = now - timedelta(minutes=now.minute % 10, seconds=now.second, microseconds=now.microsecond)
    queue.enqueue(session, "warm_plan", key=f"warm_plan:{warm_slot:%Y%m%d%H%M}", run_at=warm_slot)
