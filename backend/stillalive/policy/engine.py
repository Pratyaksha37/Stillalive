"""Policy engine: from a rule and what we know about a resource, compute its state, its next
risk with a date, when the next keep-safe action is due, and which alerts are owed.

Pure functions only, so every decision is easy to test and to explain.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from stillalive.models import ResourceStateValue as S
from stillalive.rules import Rule

ALERT_THRESHOLDS: tuple[tuple[str, timedelta], ...] = (
    ("7d", timedelta(days=7)),
    ("72h", timedelta(hours=72)),
    ("24h", timedelta(hours=24)),
)
ALERTING_RISKS = {"suspension", "deletion", "expiry", "restore_window_closes"}
EXPIRING_WINDOW = timedelta(days=7)
# A keep-safe run may be late by this much before the owner is warned.
KEEP_SAFE_GRACE = timedelta(hours=12)


@dataclass
class Snapshot:
    observed: S
    created_at: datetime
    state_since: datetime | None = None
    last_activity_at: datetime | None = None
    expires_at: datetime | None = None
    actions_enabled: bool = True


@dataclass
class Assessment:
    state: S
    next_risk: str | None = None
    next_risk_at: datetime | None = None
    keep_safe_due_at: datetime | None = None
    explanation: str = ""
    alerts: list[str] = field(default_factory=list)

    @property
    def risk_label(self) -> str:
        if not self.next_risk or not self.next_risk_at:
            return "No risk"
        return f"{self.next_risk.replace('_', ' ')} on {self.next_risk_at:%b %d, %Y %H:%M} UTC"


def _inactivity_base(snap: Snapshot) -> datetime:
    return snap.last_activity_at or snap.created_at


def assess(rule: Rule, snap: Snapshot, now: datetime) -> Assessment:
    fc = rule.failure_class
    if snap.observed is S.deleted:
        return Assessment(state=S.deleted, explanation="The platform reports this resource is gone.")

    if fc == "scales_to_zero":
        return Assessment(
            state=S.active if snap.observed in (S.unknown, S.sleeping) else snap.observed,
            explanation="Scales to zero and resumes in milliseconds; no action needed.",
        )

    if fc == "sleeps":
        return _assess_sleeper(rule, snap, now)

    if fc == "expires":
        return _with_alerts(_assess_expiry(rule, snap, now), snap, now, preventable=False)

    if fc in ("suspended", "suspended_then_deleted"):
        return _assess_suspender(rule, snap, now)

    return Assessment(state=snap.observed, explanation=f"Unknown failure class '{fc}'.")


def _assess_sleeper(rule: Rule, snap: Snapshot, now: datetime) -> Assessment:
    if snap.observed is S.suspended:
        return Assessment(state=S.suspended, explanation="Suspended by the platform.")
    idle = timedelta(minutes=rule.get("idle_minutes", 15))
    if snap.last_activity_at is None:
        return Assessment(
            state=S.sleeping if snap.observed is S.unknown else snap.observed,
            explanation="No recent request seen; assume asleep until woken.",
        )
    sleep_at = snap.last_activity_at + idle
    if now >= sleep_at:
        return Assessment(
            state=S.sleeping,
            explanation=f"No traffic for {int(idle.total_seconds() // 60)} min; the service sleeps "
            f"and takes about {rule.get('wake_seconds', 60)} s to wake.",
        )
    return Assessment(
        state=S.active,
        next_risk="sleep",
        next_risk_at=sleep_at,
        explanation="Awake; will sleep after the idle period. Sleeping loses no data.",
    )


def _assess_expiry(rule: Rule, snap: Snapshot, now: datetime) -> Assessment:
    expires_at = snap.expires_at or snap.created_at + timedelta(days=rule.get("expires_after_days", 30))
    if now >= expires_at:
        return Assessment(state=S.deleted, explanation="Expiry date has passed.")
    state = S.expiring if expires_at - now <= EXPIRING_WINDOW else S.active
    if snap.observed is S.suspended:
        state = S.suspended
    return Assessment(
        state=state,
        next_risk="expiry",
        next_risk_at=expires_at,
        explanation="Free database expires on a fixed date; back up and migrate before then.",
    )


def _assess_suspender(rule: Rule, snap: Snapshot, now: datetime) -> Assessment:
    if snap.observed is S.suspended:
        since = snap.state_since or now
        if rule.failure_class == "suspended_then_deleted":
            delete_at = since + timedelta(days=rule.get("delete_after_suspend_days", 21))
            a = Assessment(
                state=S.suspended,
                next_risk="deletion",
                next_risk_at=delete_at,
                explanation="Suspended; the platform deletes it unless resumed before this date.",
            )
        else:
            closes = since + timedelta(days=rule.get("restorable_days", 90))
            a = Assessment(
                state=S.suspended,
                next_risk="restore_window_closes",
                next_risk_at=closes,
                explanation="Paused; it can be restored until this date.",
            )
        return _with_alerts(a, snap, now, preventable=False)

    base = _inactivity_base(snap)
    suspend_at = base + timedelta(days=rule.get("inactivity_days", 7))
    interval = timedelta(days=rule.get("keep_safe_interval_days", 3))
    keep_safe_due = base + interval if snap.last_activity_at else now
    state = snap.observed if snap.observed not in (S.unknown,) else S.active
    if snap.observed is S.unknown and now >= suspend_at:
        state = S.unknown
    a = Assessment(
        state=state,
        next_risk="suspension",
        next_risk_at=suspend_at,
        keep_safe_due_at=keep_safe_due,
        explanation=(
            f"Suspended after {rule.get('inactivity_days')} days without "
            f"{rule.get('activity', 'activity')}; a keep-safe read runs every "
            f"{interval.days} days to prevent it."
        ),
    )
    return _with_alerts(a, snap, now, preventable=True)


def _with_alerts(a: Assessment, snap: Snapshot, now: datetime, *, preventable: bool) -> Assessment:
    """Owed alert thresholds. A preventable risk only alerts once keep-safe has fallen behind,
    otherwise every 7-day window would warn on day one."""
    if a.next_risk not in ALERTING_RISKS or a.next_risk_at is None or now >= a.next_risk_at:
        return a
    if preventable and snap.actions_enabled and a.keep_safe_due_at is not None:
        if now < a.keep_safe_due_at + KEEP_SAFE_GRACE:
            return a
    remaining = a.next_risk_at - now
    a.alerts = [label for label, delta in ALERT_THRESHOLDS if remaining <= delta]
    return a


def alert_dedupe_key(resource_id: str, risk: str, risk_at: datetime, threshold: str) -> str:
    return f"{resource_id}:{risk}:{risk_at:%Y%m%d}:{threshold}"
