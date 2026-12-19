from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import respx
from sqlalchemy import select

from stillalive import budget, warming
from stillalive.db import utcnow
from stillalive.models import AwakePeriod, Event, Job, Project, WarmWindow

from .conftest import make_resource


def _render(session, project, name="api"):
    return make_resource(
        session, project, None, "render", "web_service", url=f"https://{name}.example", name=name
    )


def test_overlapping_awake_periods_are_merged(session, project):
    r = _render(session, project)
    t = datetime(2026, 12, 10, 12, tzinfo=UTC)
    for minutes in (0, 5, 60):  # 0-15 and 5-20 overlap; 60-75 is separate
        budget.record_awake(session, r, t + timedelta(minutes=minutes), "wake")
    session.flush()
    used = budget.hours_used(session, [r.id], t - timedelta(days=1), t + timedelta(days=1))
    assert used[r.id] == round(35 / 60, 2)


def test_non_sleepers_do_not_count(session, project):
    db = make_resource(session, project, None, "supabase", "postgres", external_id="abc")
    budget.record_awake(session, db, utcnow(), "wake")
    session.flush()
    assert session.scalars(select(AwakePeriod)).all() == []


def test_window_intervals_follow_local_time_across_dst():
    tz = ZoneInfo("America/New_York")
    w = WarmWindow(days=list(range(7)), start_local="09:00", end_local="17:00", enabled=True)
    # US DST ends Nov 1, 2026: 09:00 local is 13:00 UTC before and 14:00 UTC after.
    before = budget.window_intervals(
        w, tz, datetime(2026, 10, 31, tzinfo=UTC), datetime(2026, 11, 1, tzinfo=UTC)
    )
    after = budget.window_intervals(
        w, tz, datetime(2026, 11, 2, tzinfo=UTC), datetime(2026, 11, 3, tzinfo=UTC)
    )
    assert before[0][0].astimezone(UTC).hour == 13
    assert after[0][0].astimezone(UTC).hour == 14


def test_boost_covers_recruiter_hours_for_72_hours(project):
    now = datetime(2026, 12, 14, 8, tzinfo=UTC)
    w = budget.boost_window(project, now)
    intervals = budget.window_intervals(w, ZoneInfo("UTC"), now, now + timedelta(days=5))
    assert len(intervals) == 3
    assert sum((e - s).total_seconds() for s, e in intervals) / 3600 == 27


def test_plan_drops_low_priority_windows_first(session, user, project):
    project.priority = 1
    other = Project(user_id=user.id, name="side-project", priority=50)
    session.add(other)
    session.flush()
    _render(session, project, "main")
    _render(session, other, "side")
    always = dict(days=list(range(7)), start_local="00:00", end_local="23:59", enabled=True)
    session.add_all(
        [
            WarmWindow(project_id=project.id, label="main", **always),
            WarmWindow(project_id=other.id, label="side", **always),
        ]
    )
    session.flush()
    now = datetime(2026, 12, 1, 0, 5, tzinfo=UTC)
    (plan,) = budget.plan_user(session, user, now)
    decisions = {w.label: w.accepted for w in plan.windows}
    # Each 24/7 window needs ~743 h; only one fits under the 675 h cap... neither does on its own.
    assert decisions == {"main": False, "side": False}
    # A business-hours window fits, and priority decides who gets the rest.
    for w in session.scalars(select(WarmWindow)):
        w.start_local, w.end_local, w.days = "09:00", "18:00", [0, 1, 2, 3, 4]
    session.flush()
    (plan,) = budget.plan_user(session, user, now)
    assert [w.label for w in plan.windows] == ["main", "side"]
    assert plan.windows[0].accepted
    assert plan.projected <= plan.cap


def test_never_warm_past_the_cap(session, user, project):
    r = _render(session, project)
    now = utcnow()
    start, _ = budget.month_bounds(now)
    session.add(
        AwakePeriod(resource_id=r.id, started_at=start, ended_at=start + timedelta(hours=700), source="wake")
    )
    session.flush()
    (plan,) = budget.plan_user(session, user, max(now, start + timedelta(hours=701)))
    assert not budget.can_warm(plan, 1)


@respx.mock
def test_warm_job_wakes_and_records_usage(session, user, project):
    r = _render(session, project)
    route = respx.get(url__startswith="https://api.example").mock(return_value=httpx.Response(200))
    window = WarmWindow(
        project_id=project.id, label="interviews", days=list(range(7)), start_local="00:00", end_local="23:59"
    )
    session.add(window)
    session.flush()
    warming.schedule(session, utcnow())
    job = session.scalar(select(Job).where(Job.type == "warm"))
    assert job is not None
    warming.warm(session, job.payload["window_id"], job.payload["pool"])
    assert route.called
    assert session.scalar(select(AwakePeriod).where(AwakePeriod.source == "warm")).resource_id == r.id
    ev = session.scalar(select(Event).where(Event.type == "warm"))
    assert "undo" in ev.payload


def test_budget_endpoint_and_boost(client, auth):
    p = client.post("/api/projects", headers=auth, json={"name": "rag"}).json()
    client.post(
        f"/api/projects/{p['id']}/resources",
        headers=auth,
        json={"provider": "render", "kind": "web_service", "name": "api", "url": "https://a.example"},
    )
    boost = client.post(f"/api/projects/{p['id']}/boost", headers=auth)
    assert boost.status_code == 201 and boost.json()["kind"] == "boost"
    bad = client.post(f"/api/projects/{p['id']}/windows", headers=auth, json={"days": [9]})
    assert bad.status_code == 422
    (pool,) = client.get("/api/budget", headers=auth).json()
    assert pool["allowance_hours"] == 750 and pool["windows"][0]["kind"] == "boost"
