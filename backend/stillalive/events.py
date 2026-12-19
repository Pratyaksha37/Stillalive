from typing import Any

from sqlalchemy.orm import Session

from stillalive.models import Actor, Event, Resource


def record(
    session: Session,
    type: str,
    *,
    resource: Resource | None = None,
    user_id: str | None = None,
    actor: Actor = Actor.system,
    **payload: Any,
) -> Event:
    """Append an event. Actions should include `reason`, `response` and `undo` in the payload."""
    if resource is not None and user_id is None:
        user_id = resource.project.user_id
    event = Event(
        type=type,
        resource_id=resource.id if resource else None,
        user_id=user_id,
        actor=actor,
        payload=payload,
    )
    session.add(event)
    return event
