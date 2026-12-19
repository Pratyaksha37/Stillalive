"""README status badge: "demo | verified 2h ago · ready in 4s"."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive.models import Event, Project, Wake, WakeStatus

CHAR_WIDTH = 6.6


def _ago(then: datetime, now: datetime) -> str:
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)}m ago"
    if minutes < 48 * 60:
        return f"{minutes // 60}h ago"
    return f"{minutes // 1440}d ago"


def badge_text(session: Session, project: Project, now: datetime) -> tuple[str, str]:
    """Return (message, color) from the latest passing check and the latest ready wake."""
    checks = session.scalars(
        select(Event)
        .where(Event.type.in_(["health_check", "wake_finished"]), Event.user_id == project.user_id)
        .order_by(Event.created_at.desc())
        .limit(200)
    ).all()
    passed = next(
        (
            e
            for e in checks
            if e.payload.get("project_id") == project.id
            and (e.payload.get("ok") is True or e.payload.get("status") == "ready")
        ),
        None,
    )
    last_wake = session.scalars(
        select(Wake)
        .where(Wake.project_id == project.id, Wake.status == WakeStatus.ready)
        .order_by(Wake.started_at.desc())
    ).first()
    if passed is None:
        return "not verified yet", "#9f9f9f"
    message = f"verified {_ago(passed.created_at, now)}"
    if last_wake and last_wake.seconds is not None:
        message += f" · ready in {last_wake.seconds:.0f}s"
    age_hours = (now - passed.created_at).total_seconds() / 3600
    color = "#2f8f5b" if age_hours <= 26 else "#c98a00"
    latest = next((e for e in checks if e.payload.get("project_id") == project.id), None)
    if latest is not None and latest.payload.get("ok") is False:
        return f"failing · last ok {_ago(passed.created_at, now)}", "#c0392b"
    return message, color


def render_svg(label: str, message: str, color: str) -> str:
    lw = int(len(label) * CHAR_WIDTH + 12)
    mw = int(len(message) * CHAR_WIDTH + 12)
    total = lw + mw
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{total}" height="20" role="img" aria-label="{esc(label)}: {esc(message)}">
<title>{esc(label)}: {esc(message)}</title>
<clipPath id="r"><rect width="{total}" height="20" rx="3"/></clipPath>
<g clip-path="url(#r)"><rect width="{lw}" height="20" fill="#555"/><rect x="{lw}" width="{mw}" height="20" fill="{color}"/></g>
<g fill="#fff" text-anchor="middle" font-family="Verdana,DejaVu Sans,sans-serif" font-size="11">
<text x="{lw / 2}" y="14">{esc(label)}</text><text x="{lw + mw / 2}" y="14">{esc(message)}</text></g>
</svg>"""
