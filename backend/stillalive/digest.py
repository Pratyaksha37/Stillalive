"""Weekly digest: what changed, what is at risk next week, free hours used."""

from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive import alerts, budget
from stillalive.models import Event, Project, Resource, ResourceState, User

COUNTED = {
    "keep_safe": "keep-safe reads",
    "wake_finished": "wakes",
    "warm": "warm-ups",
    "alert_sent": "alerts",
    "state_changed": "state changes",
    "migration_step": "migration steps",
}


def build(session: Session, user: User, now: datetime) -> tuple[str, str]:
    since = now - timedelta(days=7)
    rows = session.scalars(select(Event).where(Event.user_id == user.id, Event.created_at > since)).all()
    counts = Counter(e.type for e in rows if e.type in COUNTED)
    changes = [e for e in rows if e.type == "state_changed"]

    at_risk = session.execute(
        select(Resource, ResourceState)
        .join(ResourceState, ResourceState.resource_id == Resource.id)
        .join(Project)
        .where(
            Project.user_id == user.id,
            Project.archived.is_(False),
            ResourceState.next_risk.is_not(None),
            ResourceState.next_risk != "sleep",
            ResourceState.next_risk_at < now + timedelta(days=7),
        )
        .order_by(ResourceState.next_risk_at)
    ).all()

    lines = ["Last 7 days"]
    if counts:
        lines += [f"  {counts[k]} {label}" for k, label in COUNTED.items() if counts[k]]
    else:
        lines.append("  No automated activity.")
    for e in changes[:10]:
        lines.append(
            f"  {e.payload.get('previous')} -> {e.payload.get('current')}: {e.payload.get('detail', '')}"
        )

    lines += ["", "At risk next week"]
    if at_risk:
        for resource, state in at_risk:
            lines.append(
                f"  {resource.name} ({resource.provider}): {state.next_risk.replace('_', ' ')} "
                f"on {state.next_risk_at:%a %b %d}"
            )
    else:
        lines.append("  Nothing. Every resource is protected for at least a week.")

    plans = budget.plan_user(session, user, now)
    if plans:
        lines += ["", "Free hours this month"]
        for p in plans:
            lines.append(
                f"  {p.provider}: {p.used:.0f} h used, {p.projected:.0f} h projected of {p.allowance:.0f} h"
            )

    subject = (
        f"Stillalive weekly: {len(at_risk)} at risk next week" if at_risk else "Stillalive weekly: all safe"
    )
    return subject, "\n".join(lines)


def send(session: Session, user: User, now: datetime) -> None:
    if (user.alert_channels or {}).get("digest") is False:
        return
    subject, body = build(session, user, now)
    alerts.dispatch(
        session, user, alerts.Alert(subject=subject, body=body, dedupe_key=f"digest:{user.id}:{now:%G%V}")
    )
