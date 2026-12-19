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
