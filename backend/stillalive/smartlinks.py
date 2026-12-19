"""Smart links: `/p/<slug>` wakes a project's chain and redirects once it really works."""

import hashlib
import re
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from stillalive import wake as wakes
from stillalive.db import utcnow
from stillalive.models import Project, Visit, Wake, WakeStatus
from stillalive.rules import get_rule

# Link previews, crawlers and email security scanners open links automatically.
BOT_PATTERN = re.compile(
    r"bot|crawl|spider|slurp|preview|facebookexternalhit|embedly|quora link|whatsapp|telegram|"
    r"discord|slack|linkedin|skype|vkshare|outlook|microsoft office|ms-office|proofpoint|mimecast|"
    r"barracuda|safelinks|urldefense|headlesschrome|python-requests|python-httpx|curl|wget|go-http",
    re.IGNORECASE,
)

PER_IP_LIMIT = 10  # visits per IP per link per 10 minutes
PER_LINK_WAKES_PER_HOUR = 6  # new wakes started per link per hour
FAILED_WAKE_COOLDOWN = timedelta(minutes=5)
DEFAULT_WARM_FOR = timedelta(minutes=10)


def is_bot(user_agent: str, method: str = "GET") -> bool:
    if method.upper() == "HEAD" or not user_agent.strip():
        return True
    return bool(BOT_PATTERN.search(user_agent))


def hash_ip(ip: str) -> str:
    day = utcnow().strftime("%Y-%m-%d")  # daily rotating salt: counts work, IPs are not kept
    return hashlib.sha256(f"{day}:{ip}".encode()).hexdigest()


@dataclass
class VisitDecision:
    action: str  # redirect | wait | rate_limited | not_found | unavailable
    visit_id: str | None = None
    wake_id: str | None = None
    redirect_url: str | None = None
    fallback_url: str | None = None
    project_name: str | None = None
    expected_seconds: int = 60


def project_for_slug(session: Session, slug: str) -> Project | None:
    return session.scalar(select(Project).where(Project.smart_link_slug == slug))


def _expected_seconds(project: Project) -> int:
    seconds = [
        int(get_rule(r.provider, r.kind).get("wake_seconds", 5) if get_rule(r.provider, r.kind) else 5)
        for r in project.resources
    ]
    return max(seconds, default=10) + 10


def _warm_window(project: Project) -> timedelta:
    minutes = [
        get_rule(r.provider, r.kind).get("idle_minutes")
        for r in project.resources
        if get_rule(r.provider, r.kind) and get_rule(r.provider, r.kind).get("idle_minutes")
    ]
    return timedelta(minutes=min(minutes)) if minutes else DEFAULT_WARM_FOR


def handle_visit(session: Session, slug: str, ip: str, user_agent: str, method: str = "GET") -> VisitDecision:
    project = project_for_slug(session, slug)
    if project is None or project.archived or not project.redirect_url:
        return VisitDecision(action="not_found")
    now = utcnow()
    ip_hash = hash_ip(ip)
    bot = is_bot(user_agent, method)
    base = dict(
        redirect_url=project.redirect_url,
        fallback_url=project.fallback_url,
        project_name=project.name,
        expected_seconds=_expected_seconds(project),
    )

    recent_from_ip = session.scalar(
        select(func.count(Visit.id)).where(
            Visit.project_id == project.id,
            Visit.ip_hash == ip_hash,
            Visit.created_at > now - timedelta(minutes=10),
        )
    )
    visit = Visit(project_id=project.id, ip_hash=ip_hash, user_agent=user_agent[:512], is_bot=bot)
    session.add(visit)
    session.flush()

    if recent_from_ip >= PER_IP_LIMIT:
        visit.outcome = "rate_limited"
        return VisitDecision(action="rate_limited", visit_id=visit.id, **base)

    last = wakes.last_wake(session, project)
    if (
        last
        and last.status is WakeStatus.ready
        and last.finished_at
        and now - last.finished_at < _warm_window(project)
    ):
        visit.outcome = "redirected_warm"
        visit.waited_seconds = 0.0
        return VisitDecision(action="redirect", visit_id=visit.id, wake_id=last.id, **base)

    running = wakes.active_wake(session, project)
    if running is None:
        blocked = _wake_blocked(session, project, last, now)
        if blocked:
            visit.outcome = blocked
            return VisitDecision(action="unavailable", visit_id=visit.id, **base)
    wake, _ = wakes.start_wake(session, project, trigger="bot" if bot else "visit")
    visit.wake_id = wake.id
    if bot:
        visit.outcome = "warmup"
    return VisitDecision(action="wait", visit_id=visit.id, wake_id=wake.id, **base)


def _wake_blocked(session: Session, project: Project, last: Wake | None, now) -> str | None:
    """Stop someone repeatedly hitting a link to burn the owner's free hours."""
    if last and last.status in (WakeStatus.failed, WakeStatus.timeout) and last.finished_at:
        if now - last.finished_at < FAILED_WAKE_COOLDOWN:
            return "cooldown"
    wakes_last_hour = session.scalar(
        select(func.count(Wake.id)).where(
            Wake.project_id == project.id, Wake.started_at > now - timedelta(hours=1)
        )
    )
    if wakes_last_hour >= PER_LINK_WAKES_PER_HOUR:
        return "link_rate_limited"
    return None


def visit_status(session: Session, visit_id: str) -> dict | None:
    visit = session.get(Visit, visit_id)
    if visit is None:
        return None
    project = session.get(Project, visit.project_id)
    if not visit.js_confirmed:
        visit.js_confirmed = True  # a real browser ran the loading page's script
    wake = session.get(Wake, visit.wake_id) if visit.wake_id else None
    status = wake.status.value if wake else "ready"
    elapsed = (utcnow() - visit.created_at).total_seconds()
    if wake and wake.status is WakeStatus.waking and utcnow() - wake.started_at > wakes.WAKE_TIMEOUT:
        status = "timeout"
    if status == "ready" and visit.outcome in ("pending", "warmup"):
        visit.outcome = "reached_demo"
        visit.waited_seconds = round(elapsed, 1)
    elif status in ("failed", "timeout") and visit.outcome == "pending":
        visit.outcome = "saw_fallback"
        visit.waited_seconds = round(elapsed, 1)
    return {
        "status": status,
        "elapsed": round(elapsed, 1),
        "steps": wake.steps if wake else [],
        "detail": wake.detail if wake else None,
        "redirect_url": project.redirect_url,
        "fallback_url": project.fallback_url,
    }


def visit_left(session: Session, visit_id: str) -> None:
    visit = session.get(Visit, visit_id)
    if visit is None or visit.outcome not in ("pending",):
        return
    visit.js_confirmed = True
    visit.outcome = "left_during_wake"
    visit.waited_seconds = round((utcnow() - visit.created_at).total_seconds(), 1)


def analytics(session: Session, project: Project, days: int = 30) -> dict:
    since = utcnow() - timedelta(days=days)
    visits = session.scalars(
        select(Visit).where(Visit.project_id == project.id, Visit.created_at > since)
    ).all()
    # Humans: not a known bot, and the loading page's script ran (scanners rarely run JS).
    humans = [v for v in visits if not v.is_bot and (v.js_confirmed or v.outcome == "redirected_warm")]
    waits = sorted(v.waited_seconds for v in humans if v.waited_seconds is not None)
    wake_rows = session.scalars(
        select(Wake).where(
            Wake.project_id == project.id, Wake.started_at > since, Wake.finished_at.is_not(None)
        )
    ).all()
    ready_times = sorted(
        w.seconds for w in wake_rows if w.status is WakeStatus.ready and w.seconds is not None
    )
    return {
        "days": days,
        "visits": len(humans),
        "bot_warmups": len(
            [v for v in visits if v.is_bot or not (v.js_confirmed or v.outcome == "redirected_warm")]
        ),
        "left_during_wake": len([v for v in humans if v.outcome == "left_during_wake"]),
        "reached_demo": len([v for v in humans if v.outcome in ("reached_demo", "redirected_warm")]),
        "median_wait_seconds": _median(waits),
        "wakes": len(wake_rows),
        "median_wake_seconds": _median(ready_times),
        "failed_wakes": len([w for w in wake_rows if w.status is not WakeStatus.ready]),
    }


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else round((values[mid - 1] + values[mid]) / 2, 1)
