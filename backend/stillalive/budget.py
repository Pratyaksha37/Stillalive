"""Free-hours budgets and warm windows.

Render gives each workspace 750 free instance hours a month. Warm windows are opt-in, bounded
and planned against that allowance: when the forecast would cross the cap, windows are dropped
by project priority, and a service is never warmed if that would push the account over.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive.models import AwakePeriod, Project, Resource, User, WarmWindow
from stillalive.rules import get_rule

# Keep this share of the allowance for real visitors we cannot see.
RESERVE = 0.10
ALERT_AT = 0.80
BOOST_HOURS = 72
WARM_SLOT = timedelta(minutes=10)


def month_bounds(now: datetime) -> tuple[datetime, datetime]:
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def sleeper_rule(resource: Resource):
    rule = get_rule(resource.provider, resource.kind)
    if rule and rule.failure_class == "sleeps" and rule.get("free_hours_per_month"):
        return rule
    return None


def pool_key(resource: Resource) -> str:
    owner = resource.connection_id or f"user:{resource.project.user_id}"
    return f"{resource.provider}:{owner}"


def record_awake(session: Session, resource: Resource, at: datetime, source: str) -> None:
    rule = sleeper_rule(resource)
    if rule is None:
        return
    idle = timedelta(minutes=rule.get("idle_minutes", 15))
    session.add(AwakePeriod(resource_id=resource.id, started_at=at, ended_at=at + idle, source=source))


def _merged_hours(periods: list[tuple[datetime, datetime]], lo: datetime, hi: datetime) -> float:
    clipped = sorted((max(s, lo), min(e, hi)) for s, e in periods if e > lo and s < hi)
    total = timedelta()
    cur_s = cur_e = None
    for s, e in clipped:
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += cur_e - cur_s
    return total.total_seconds() / 3600


def hours_used(session: Session, resource_ids: list[str], lo: datetime, hi: datetime) -> dict[str, float]:
    rows = session.execute(
        select(AwakePeriod.resource_id, AwakePeriod.started_at, AwakePeriod.ended_at).where(
            AwakePeriod.resource_id.in_(resource_ids), AwakePeriod.ended_at > lo, AwakePeriod.started_at < hi
        )
    ).all()
    by_resource: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for rid, s, e in rows:
        by_resource[rid].append((s, e))
    return {rid: round(_merged_hours(by_resource.get(rid, []), lo, hi), 2) for rid in resource_ids}


# --- warm windows -----------------------------------------------------------------------


def _parse_hm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def window_intervals(
    window: WarmWindow, tz: ZoneInfo, lo: datetime, hi: datetime
) -> list[tuple[datetime, datetime]]:
    """UTC intervals when the window is open between lo and hi. Handles DST via zoneinfo."""
    if not window.enabled:
        return []
    if window.starts_at:
        lo = max(lo, window.starts_at)
    if window.ends_at:
        hi = min(hi, window.ends_at)
    if lo >= hi:
        return []
    start_t, end_t = _parse_hm(window.start_local), _parse_hm(window.end_local)
    out = []
    day = lo.astimezone(tz).date() - timedelta(days=1)
    last = hi.astimezone(tz).date()
    while day <= last:
        if day.weekday() in (window.days or []):
            s = datetime.combine(day, start_t, tz)
            e = datetime.combine(day if end_t > start_t else day + timedelta(days=1), end_t, tz)
            s, e = max(s, lo), min(e, hi)
            if s < e:
                out.append((s, e))
        day += timedelta(days=1)
    return out


def window_open(window: WarmWindow, tz: ZoneInfo, now: datetime) -> bool:
    return bool(window_intervals(window, tz, now, now + timedelta(seconds=1)))


def boost_window(project: Project, now: datetime) -> WarmWindow:
    """'Applied today': warm during recruiter hours (09:00-18:00 local) for the next 72 hours."""
    return WarmWindow(
        project_id=project.id,
        kind="boost",
        label="Applied today",
        days=list(range(7)),
        start_local="09:00",
        end_local="18:00",
        starts_at=now,
        ends_at=now + timedelta(hours=BOOST_HOURS),
        enabled=True,
    )


# --- planning ---------------------------------------------------------------------------


@dataclass
class WindowPlan:
    window_id: str
    project_id: str
    project_name: str
    label: str
    kind: str
    hours: float
    accepted: bool
    reason: str = ""


@dataclass
class PoolPlan:
    key: str
    provider: str
    allowance: float
    used: float
    background_forecast: float
    planned: float
    projected: float
    resources: list[str] = field(default_factory=list)
    windows: list[WindowPlan] = field(default_factory=list)

    @property
    def cap(self) -> float:
        return self.allowance * (1 - RESERVE)

    @property
    def used_share(self) -> float:
        return self.used / self.allowance if self.allowance else 0.0


def plan_user(session: Session, user: User, now: datetime) -> list[PoolPlan]:
    tz = ZoneInfo(user.timezone or "UTC")
    month_start, month_end = month_bounds(now)
    resources = session.scalars(
        select(Resource).join(Project).where(Project.user_id == user.id, Project.archived.is_(False))
    ).all()
    pools: dict[str, list[Resource]] = defaultdict(list)
    for r in resources:
        if sleeper_rule(r):
            pools[pool_key(r)].append(r)

    plans = []
    elapsed = max((now - month_start).total_seconds(), 3600.0)
    remaining = (month_end - now).total_seconds()
    for key, members in pools.items():
        rule = sleeper_rule(members[0])
        used_by = hours_used(session, [r.id for r in members], month_start, now)
        used = round(sum(used_by.values()), 2)
        # Usage outside warm windows (visits, wakes) continues at this month's rate so far.
        warm_used = _warm_hours(session, [r.id for r in members], month_start, now)
        background = round(max(used - warm_used, 0.0) / elapsed * remaining, 2)
        plan = PoolPlan(
            key=key,
            provider=members[0].provider,
            allowance=float(rule.get("free_hours_per_month")),
            used=used,
            background_forecast=background,
            planned=0.0,
            projected=0.0,
            resources=[r.id for r in members],
        )
        by_project: dict[str, list[Resource]] = defaultdict(list)
        for r in members:
            by_project[r.project_id].append(r)
        projects = {r.project_id: r.project for r in members}
        windows = session.scalars(
            select(WarmWindow).where(
                WarmWindow.project_id.in_(list(by_project)), WarmWindow.enabled.is_(True)
            )
        ).all()
        # Boosts first, then project priority (lower number wins), then oldest.
        windows = sorted(
            windows, key=lambda w: (w.kind != "boost", projects[w.project_id].priority, w.created_at)
        )
        budget_left = plan.cap - used - background
        for w in windows:
            open_hours = (
                sum((e - s).total_seconds() for s, e in window_intervals(w, tz, now, month_end)) / 3600
            )
            hours = round(open_hours * len(by_project[w.project_id]), 2)
            wp = WindowPlan(
                window_id=w.id,
                project_id=w.project_id,
                project_name=projects[w.project_id].name,
                label=w.label or w.kind,
                kind=w.kind,
                hours=hours,
                accepted=hours <= budget_left,
            )
            if wp.accepted:
                budget_left -= hours
                plan.planned += hours
            else:
                wp.reason = (
                    f"Needs {hours:.0f} h but only {max(budget_left, 0):.0f} h fit under the "
                    f"{plan.cap:.0f} h cap this month."
                )
            plan.windows.append(wp)
        plan.planned = round(plan.planned, 2)
        plan.projected = round(used + background + plan.planned, 2)
        plans.append(plan)
    return plans


def _warm_hours(session: Session, resource_ids: list[str], lo: datetime, hi: datetime) -> float:
    rows = session.execute(
        select(AwakePeriod.resource_id, AwakePeriod.started_at, AwakePeriod.ended_at).where(
            AwakePeriod.resource_id.in_(resource_ids),
            AwakePeriod.source == "warm",
            AwakePeriod.ended_at > lo,
            AwakePeriod.started_at < hi,
        )
    ).all()
    by_resource: dict[str, list] = defaultdict(list)
    for rid, s, e in rows:
        by_resource[rid].append((s, e))
    return sum(_merged_hours(p, lo, hi) for p in by_resource.values())


def can_warm(plan: PoolPlan, resources: int) -> bool:
    """Never warm if one more slot would push the account past its cap."""
    slot_hours = WARM_SLOT.total_seconds() / 3600 * resources
    return plan.used + slot_hours <= plan.cap
