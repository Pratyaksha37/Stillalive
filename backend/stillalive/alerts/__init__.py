"""Alert dispatch: email and Telegram, each alert sent once per dedupe key and channel."""

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive import events
from stillalive.alerts import channels
from stillalive.models import AlertLog, Resource, User

log = logging.getLogger(__name__)


@dataclass
class Alert:
    subject: str
    body: str
    dedupe_key: str
    priority: str = "normal"


def _already_sent(session: Session, key: str) -> bool:
    return session.scalar(select(AlertLog.id).where(AlertLog.dedupe_key == key)) is not None


def dispatch(session: Session, user: User, alert: Alert, resource: Resource | None = None) -> list[str]:
    """Send an alert on every configured channel. Returns the channels that delivered."""
    prefs = user.alert_channels or {}
    targets = []
    if prefs.get("email", user.email):
        targets.append(("email", prefs.get("email", user.email)))
    if prefs.get("telegram_chat_id"):
        targets.append(("telegram", prefs["telegram_chat_id"]))

    subject = ("[URGENT] " if alert.priority == "high" else "") + alert.subject
    delivered: list[str] = []
    for channel, target in targets:
        key = f"{alert.dedupe_key}:{channel}"
        if _already_sent(session, key):
            continue
        try:
            if channel == "email":
                channels.send_email(target, subject, alert.body)
            else:
                channels.send_telegram(target, f"{subject}\n\n{alert.body}")
        except Exception as exc:  # one channel failing must not block the other
            log.warning("alert via %s failed: %s", channel, exc)
            events.record(
                session,
                "alert_failed",
                resource=resource,
                user_id=user.id,
                channel=channel,
                error=str(exc),
                subject=alert.subject,
            )
            continue
        session.add(AlertLog(resource_id=resource.id if resource else None, dedupe_key=key, channel=channel))
        delivered.append(channel)
    if delivered:
        events.record(
            session,
            "alert_sent",
            resource=resource,
            user_id=user.id,
            channels=delivered,
            subject=alert.subject,
            body=alert.body,
        )
    return delivered
