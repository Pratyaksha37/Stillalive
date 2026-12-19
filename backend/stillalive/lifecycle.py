"""Glue between adapters, the policy engine, the job queue and alerts."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from stillalive import alerts, events, status_pages
from stillalive.adapters import adapter_for
from stillalive.adapters.base import Adapter, AuthError, Observation
from stillalive.db import utcnow
from stillalive.jobs import queue
from stillalive.models import (
    Actor,
    AlertLog,
    ConnectionStatus,
    ProviderConnection,
    Resource,
    ResourceState,
)
from stillalive.models import ResourceStateValue as S
from stillalive.policy.engine import Assessment, Snapshot, alert_dedupe_key, assess
from stillalive.rules import Rule, get_rule
from stillalive.security.crypto import open_sealed

log = logging.getLogger(__name__)


# Propose a migration this long before a fixed expiry, leaving time for two approvals.
MIGRATION_LEAD = timedelta(days=10)


class ActionsPaused(Exception):
    pass


def get_adapter(session: Session, resource: Resource, purpose: str) -> Adapter:
    """Decrypt the credential for one call and record its use in the audit log."""
    credential: dict = {}
    conn = resource.connection
    if conn is not None:
        if conn.status is not ConnectionStatus.ok:
            raise AuthError(f"connection '{conn.label or conn.provider}' is {conn.status.value}")
        credential = open_sealed(conn.encrypted_credential, conn.wrapped_key)
        events.record(
            session,
            "credential_used",
            resource=resource,
            connection_id=conn.id,
            provider=conn.provider,
            purpose=purpose,
        )
    return adapter_for(resource.provider, credential)


def actions_enabled(resource: Resource) -> bool:
    user = resource.project.user
    return not (
        user.actions_paused
        or resource.actions_paused
        or resource.project.archived
        or (resource.connection is not None and resource.connection.status is not ConnectionStatus.ok)
    )


def mark_connection_broken(session: Session, conn: ProviderConnection, error: str) -> None:
    if conn.status is ConnectionStatus.broken:
        return
    conn.status = ConnectionStatus.broken
    events.record(session, "connection_broken", user_id=conn.user_id, connection_id=conn.id, error=error)
    alerts.dispatch(
        session,
        conn.user,
        alerts.Alert(
            subject=f"Reconnect {conn.provider}: credential stopped working",
            body=(
                f"The {conn.provider} credential '{conn.label}' was rejected ({error}). "
                "Actions for its resources are paused until you reconnect it.\n"
                f"Reconnect: {_dashboard_url()}/connections"
            ),
            dedupe_key=f"connection-broken:{conn.id}:{utcnow():%Y%m%d}",
        ),
    )


def _dashboard_url() -> str:
    from stillalive.config import get_settings

    return get_settings().dashboard_url


def ensure_state(session: Session, resource: Resource) -> ResourceState:
    if resource.state is None:
        resource.state = ResourceState(resource_id=resource.id, state=S.unknown)
        session.add(resource.state)
    return resource.state


def apply_observation(session: Session, resource: Resource, obs: Observation, now: datetime) -> None:
    st = ensure_state(session, resource)
    if st.state is not obs.state and obs.state is not S.unknown:
        events.record(
            session,
            "state_changed",
            resource=resource,
            previous=st.state.value,
            current=obs.state.value,
            detail=obs.detail,
        )
        st.state_since = now
    st.last_checked_at = now
    if obs.last_activity_at and (not st.last_activity_at or obs.last_activity_at > st.last_activity_at):
        st.last_activity_at = obs.last_activity_at
    if obs.expires_at:
        st.expires_at = obs.expires_at
    st.detail = obs.detail
    if obs.state is not S.unknown:
        st.state = obs.state


def _platform_created_at(resource: Resource) -> datetime:
    """When the platform created the resource; owners can set it for resources added by URL."""
    raw = (resource.settings or {}).get("created_at")
    if raw:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return resource.created_at


def evaluate(session: Session, resource: Resource, rule: Rule, now: datetime) -> Assessment:
    st = ensure_state(session, resource)
    snap = Snapshot(
        observed=st.state,
        created_at=_platform_created_at(resource),
        state_since=st.state_since,
        last_activity_at=st.last_activity_at,
        expires_at=st.expires_at,
        actions_enabled=actions_enabled(resource),
    )
    a = assess(rule, snap, now)
    st.state = a.state
    st.next_risk = a.next_risk
    st.next_risk_at = a.next_risk_at
    st.rule_version = rule.version
    st.detail = a.explanation or st.detail
    return a


def schedule_followups(
    session: Session, resource: Resource, rule: Rule, a: Assessment, now: datetime
) -> None:
    if a.keep_safe_due_at and actions_enabled(resource):
        due = max(a.keep_safe_due_at, now)
        queue.enqueue(
            session,
            "keep_safe",
            key=f"keep_safe:{resource.id}:{a.keep_safe_due_at:%Y%m%d}",
            resource_id=resource.id,
            run_at=due,
            payload={"reason": f"Prevent {a.next_risk} due {a.next_risk_at:%b %d}"},
        )
    if a.alerts and a.next_risk and a.next_risk_at:
        _send_risk_alert(session, resource, rule, a, now)
    if (
        a.next_risk == "expiry"
        and a.next_risk_at
        and a.next_risk_at - now <= MIGRATION_LEAD
        and resource.connection is not None
        and actions_enabled(resource)
    ):
        queue.enqueue(
            session,
            "migration_plan",
            key=f"migration_plan:{resource.id}:{a.next_risk_at:%Y%m%d}",
            resource_id=resource.id,
        )


def _send_risk_alert(session: Session, resource: Resource, rule: Rule, a: Assessment, now: datetime) -> None:
    assert a.next_risk and a.next_risk_at
    tightest = a.alerts[-1]
    key = alert_dedupe_key(resource.id, a.next_risk, a.next_risk_at, tightest)
    if status_pages.is_incident(rule.status_page):
        events.record(session, "alert_held", resource=resource, reason="platform incident", risk=a.next_risk)
        return
    remaining = a.next_risk_at - now
    hours = int(remaining.total_seconds() // 3600)
    when = f"{hours // 24} days" if hours >= 48 else f"{hours} hours"
    recovery = rule.get("recovery")
    body = (
        f"{resource.provider.title()} {resource.kind.replace('_', ' ')} '{resource.name}' "
        f"(project {resource.project.name}) faces {a.next_risk.replace('_', ' ')} in {when}, "
        f"on {a.next_risk_at:%b %d, %Y %H:%M} UTC.\n\n{a.explanation}"
    )
    if recovery:
        body += f"\n\nWhat to do: {recovery}."
    body += f"\n\nDashboard: {_dashboard_url()}/resources/{resource.id}"
    alerts.dispatch(
        session,
        resource.project.user,
        alerts.Alert(
            subject=f"{resource.name}: {a.next_risk.replace('_', ' ')} in {when}",
            body=body,
            dedupe_key=key,
            priority=rule.get("alert_priority", "normal"),
        ),
        resource=resource,
    )
    # Mark looser thresholds as covered so a late connection doesn't send three alerts at once.
    for label in a.alerts[:-1]:
        loose = alert_dedupe_key(resource.id, a.next_risk, a.next_risk_at, label)
        for channel in ("email", "telegram"):
            if not session.query(AlertLog).filter_by(dedupe_key=f"{loose}:{channel}").first():
                session.add(
                    AlertLog(resource_id=resource.id, dedupe_key=f"{loose}:{channel}", channel=channel)
                )


def refresh(session: Session, resource: Resource, now: datetime | None = None) -> Assessment | None:
    """Observe a resource, recompute its risk, schedule keep-safe work and owed alerts."""
    now = now or utcnow()
    rule = get_rule(resource.provider, resource.kind)
    if rule is None:
        ensure_state(session, resource).detail = "No lifecycle rule for this provider and kind yet."
        return None
    try:
        adapter = get_adapter(session, resource, "observe")
        obs = adapter.observe(resource)
    except AuthError as exc:
        if resource.connection is not None:
            mark_connection_broken(session, resource.connection, str(exc))
        obs = Observation(state=S.unknown, detail=str(exc))
    apply_observation(session, resource, obs, now)
    _allowance_alert(session, resource, obs, now)
    a = evaluate(session, resource, rule, now)
    schedule_followups(session, resource, rule, a, now)
    return a


def _allowance_alert(session: Session, resource: Resource, obs: Observation, now: datetime) -> None:
    """Monthly compute or credit allowances (Neon compute hours): warn once at 80%."""
    share = obs.raw.get("compute_share")
    if share is None or share < 0.8:
        return
    alerts.dispatch(
        session,
        resource.project.user,
        alerts.Alert(
            subject=f"{resource.name}: {share:.0%} of free compute used",
            body=f"{obs.detail} Optional warming is paused for this resource until the period resets.",
            dedupe_key=f"allowance-80:{resource.id}:{now:%Y%m}",
        ),
        resource=resource,
    )


def recover(session: Session, resource: Resource) -> str:
    """Owner-requested recovery of a paused or suspended resource, where the platform allows it."""
    adapter = get_adapter(session, resource, "recover")
    if hasattr(adapter, "restore"):
        result = adapter.restore(resource)
    elif hasattr(adapter, "resume"):
        result = adapter.resume(resource)
    else:
        rule = get_rule(resource.provider, resource.kind)
        raise ActionsPaused(
            (rule.get("recovery") if rule else None)
            or "This platform has no recovery API; check its dashboard."
        )
    events.record(
        session,
        "recovery_requested",
        resource=resource,
        actor=Actor.user,
        detail=result.detail,
        undo=result.undo,
    )
    return result.detail


def keep_safe(session: Session, resource: Resource, reason: str, now: datetime | None = None) -> None:
    now = now or utcnow()
    rule = get_rule(resource.provider, resource.kind)
    if not actions_enabled(resource):
        events.record(
            session, "action_skipped", resource=resource, action="keep_safe", reason="actions paused"
        )
        raise ActionsPaused("actions are paused for this resource")
    if rule and status_pages.is_incident(rule.status_page):
        events.record(
            session, "action_deferred", resource=resource, action="keep_safe", reason="platform incident"
        )
        queue.enqueue(
            session,
            "keep_safe",
            key=f"keep_safe:{resource.id}:incident:{now:%Y%m%d%H}",
            resource_id=resource.id,
            run_at=now + timedelta(hours=1),
            payload={"reason": reason},
        )
        return
    adapter = get_adapter(session, resource, "keep_safe")
    result = adapter.keep_safe(resource)
    events.record(
        session,
        "keep_safe",
        resource=resource,
        ok=result.ok,
        reason=reason,
        detail=result.detail,
        response=result.response,
        undo=result.undo,
    )
    if result.ok and result.activity_at:
        st = ensure_state(session, resource)
        st.last_activity_at = result.activity_at
    if rule:
        a = evaluate(session, resource, rule, now)
        schedule_followups(session, resource, rule, a, now)
