"""Runs warm windows: every 10 minutes inside an accepted window, wake the project's sleepers."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive import alerts, budget, events, lifecycle
from stillalive.db import utcnow
from stillalive.jobs import queue
from stillalive.models import AlertLog, Project, Resource, User, WarmWindow


def schedule(session: Session, now: datetime) -> None:
    users = session.scalars(
        select(User).join(Project).join(WarmWindow).where(WarmWindow.enabled.is_(True)).distinct()
    ).all()
    slot = int(now.timestamp() // budget.WARM_SLOT.total_seconds())
    for user in users:
        tz = ZoneInfo(user.timezone or "UTC")
        for plan in budget.plan_user(session, user, now):
            _budget_alerts(session, user, plan, now)
            for wp in plan.windows:
                window = session.get(WarmWindow, wp.window_id)
                if not budget.window_open(window, tz, now):
                    continue
                if not wp.accepted:
                    _note_dropped(session, user, wp, now)
                    continue
                queue.enqueue(
                    session,
                    "warm",
                    key=f"warm:{window.id}:{plan.key}:{slot}",
                    payload={"window_id": window.id, "pool": plan.key},
                )


def _note_dropped(session: Session, user: User, wp: budget.WindowPlan, now: datetime) -> None:
    key = f"window-dropped:{wp.window_id}:{now:%Y%m%d}"
    if session.scalar(select(AlertLog.id).where(AlertLog.dedupe_key == key)):
        return
    session.add(AlertLog(dedupe_key=key, channel="event"))
    events.record(
        session,
        "warm_window_dropped",
        user_id=user.id,
        project_id=wp.project_id,
        window_id=wp.window_id,
        detail=f"Warm window '{wp.label}' for {wp.project_name} skipped: {wp.reason}",
    )


def _budget_alerts(session: Session, user: User, plan: budget.PoolPlan, now: datetime) -> None:
    if plan.used_share < budget.ALERT_AT:
        return
    alerts.dispatch(
        session,
        user,
        alerts.Alert(
            subject=f"{plan.provider.title()} free hours {plan.used_share:.0%} used",
            body=(
                f"{plan.used:.0f} of {plan.allowance:.0f} free {plan.provider} hours are used this month. "
                "Optional warm windows are paused once the forecast reaches the cap; visitor wake-ups "
                "keep working."
            ),
            dedupe_key=f"budget-80:{plan.key}:{now:%Y%m}",
        ),
    )


def warm(session: Session, window_id: str, pool: str) -> None:
    window = session.get(WarmWindow, window_id)
    if window is None or not window.enabled:
        return
    project = session.get(Project, window.project_id)
    if project.archived:
        return
    now = utcnow()
    user = project.user
    plan = next((p for p in budget.plan_user(session, user, now) if p.key == pool), None)
    if plan is None:
        return
    sleepers: list[Resource] = [
        r
        for r in project.resources
        if budget.sleeper_rule(r) and budget.pool_key(r) == pool and lifecycle.actions_enabled(r)
    ]
    if not sleepers:
        return
    if not budget.can_warm(plan, len(sleepers)):
        events.record(
            session,
            "warm_skipped",
            user_id=user.id,
            project_id=project.id,
            detail=f"Skipped: warming would pass the {plan.cap:.0f} h cap ({plan.used:.0f} h used).",
        )
        return
    for resource in sleepers:
        adapter = lifecycle.get_adapter(session, resource, "warm")
        result = adapter.wake(resource)
        if result.ok:
            lifecycle.ensure_state(session, resource).last_activity_at = result.activity_at or now
            budget.record_awake(session, resource, now, "warm")
        events.record(
            session,
            "warm",
            resource=resource,
            ok=result.ok,
            detail=f"Warm window '{window.label or window.kind}': {result.detail}",
            reason="Inside an opt-in warm window within the free-hours budget.",
            undo="Disable the warm window; the service sleeps again after 15 idle minutes.",
        )
